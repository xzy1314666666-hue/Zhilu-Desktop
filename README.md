# Zhilu

**Can't find a button or figure out where to start?**

Zhilu is an on-screen guide for Windows apps. Tell it what you're trying to do. It uses the window or screen area you choose to explain the next step and can point to a button right where it appears.

**[See it in action ↓](#see-it-in-action)** · [Source preview](#try-the-source-preview) · [Share feedback](https://github.com/xzy1314666666-hue/Zhilu-Desktop/issues/new)

![In a video editor, Zhilu's guidance card points to the Mask section in the right-hand panel. The available mask shapes are visible below it.](docs/media/video-editor-mask-location.png)

*In this video editor, Zhilu points to the Mask section. The arrow connects the instruction to the control you can use.*

## See it in action

### 1. Ask in your own words

> How do I isolate the black hole in this clip and add a mask?

![Zhilu's chat panel shows the user's question next to the video they're editing.](docs/media/video-editor-ask-about-mask.png)

### 2. Find the control on screen

The arrow in the first screenshot points to **Mask** in the editor's right-hand panel. The guide tells you where to look, and the row below shows the available mask shapes.

### 3. Open it and keep going

Once you've found the Mask section, you can choose a shape and see it in the preview. The screenshot below shows a circular mask selected and Zhilu offering guidance for the next step.

![A circular mask is selected in the video editor, with its shape visible in the preview and Zhilu's next-step card beside it.](docs/media/video-editor-mask-next-step.png)

## What you can do

- **Find a control.** Ask “Where's the export button?” When Zhilu identifies the button, it can highlight it on screen.
- **Work through a task.** Describe what you want to achieve, then move through the steps at your own pace. Ask Zhilu to check your progress when you need it.
- **Choose what Zhilu sees.** Share the current window, the primary screen, or a selected area. Use text-only mode for questions that don't need an image.

Zhilu is in preview. On-screen guidance can vary with the app, display scaling, and the model you choose.

## Try the source preview

**The current public preview is available as source code for Windows 11 x64.** You'll need to build it and bring your own API key. [View the v0.1.0 release](https://github.com/xzy1314666666-hue/Zhilu-Desktop/releases/tag/v0.1.0-source) · [Download the source ZIP](https://github.com/xzy1314666666-hue/Zhilu-Desktop/releases/download/v0.1.0-source/Zhilu-v0.1.0-source.zip)

<details>
<summary>Build and run on Windows</summary>

Install standard Python 3.14 for Windows x64. In the source folder, run:

```powershell
py -3.14 tools/build_windows.py
```

Find the build ZIP in `apps/sample/out/releases/v0.1.0-candidate/`. Extract the entire ZIP, then double-click `指路.exe`.

In Zhilu, open the gear menu and select **Model Service** (模型服务). Choose Volcengine Ark (Doubao), OpenAI, or Alibaba Cloud Model Studio (Beijing region). Enter your own API key and select **Test and Enable** (测试并启用). The test results show whether your model supports screen guidance and voice input. Your provider may charge for tests and usage.

For a release build, use Python 3.14.11 and a clean checkout at the matching Git tag, then run `py -3.14 tools/build_windows.py --release`. GitHub Actions builds releases using the locked dependencies.

</details>

<details>
<summary>What data does Zhilu send and save?</summary>

- While idle, Zhilu takes no screenshots, records no audio, and makes no model requests. When you submit a question using screen guidance, Zhilu sends the selected image, your question, and relevant recent conversation to your configured provider. Task follow-up can capture the task window as needed. Pausing or ending follow-up stops further capture. By default, screenshots are handled in memory.
- In text-only mode, Zhilu sends your question and recent text conversation. If you attach a file, Zhilu can extract text or render it as an image to send with your question, depending on the file type.
- Audio capture starts when you click the microphone. Recordings are handled in memory by default. The transcript appears in the input box for review. Canceling discards the result. Requests already sent to the provider cannot be recalled.
- Your API key is stored in Windows Credential Manager for the current user. You can remove it in **Model Service** (模型服务). The connection test sends sample text, a synthetic image, and synthetic audio to your configured provider.
- Text conversation records are saved under `%LOCALAPPDATA%\Zhilu\records`. You can clear them in the gear menu. Any learning notes you choose to export are written to the Obsidian vault you select. Your model provider handles received data under its own terms and account settings.

</details>

## Share feedback

If Zhilu points to the wrong spot, tell us which app and version you used, what you asked, where Zhilu pointed, and where the correct control was. A screenshot with personal information removed helps us reproduce the issue. [Open an issue](https://github.com/xzy1314666666-hue/Zhilu-Desktop/issues/new)

[GPL-3.0-only license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [Security reporting](SECURITY.md)
