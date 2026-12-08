# VideoRepair

**版本：0.0.1 · Windows 桌面软件 · 本机处理 · 禁止商业使用**

作者：[n4na41](https://github.com/n4na41) · 项目：[n4na41/VideoRepair](https://github.com/n4na41/VideoRepair) · 下载与更新：[Releases](https://github.com/n4na41/VideoRepair/releases)

## 软件说明

VideoRepair 使用原版视频中对应时间、对应位置的真实画面，局部替换目标视频中的文字水印或硬字幕。**目标视频作为底片，优先保留清晰主体与原音频。**

- 支持多个修补区域、手工保护区、动态轨道、关键帧与分段文字跟踪。
- 提供时间 / 位置对齐、差分字形遮罩、局部羽化和参考素材劣化检查。
- 支持 H.264、HEVC、FFV1 及独立音频导出，可调整分辨率、帧率、码率、采样率和声道。
- Rust / WebView2 提供桌面窗口，Python / OpenCV / FFmpeg 在本机完成处理，无需云端模型。

便携版解压后双击 `VideoRepair.exe`，保留同级 `backend` 文件夹。载入目标与原版 → 对齐并框选修补区域 → 保护清晰主体 → 预览后导出。运行环境为 Windows 10 / 11 x64，需安装 WebView2 Runtime。

启动后会在后台检查官方 GitHub 正式版本，也可点击版本旁的“检查更新”。发现新版本时显示提示与发布说明，可手动打开发布页下载；不自动下载、安装或替换文件。检查仅请求版本信息，不上传视频或本机路径；网络失败不影响视频处理。

## 软件截图介绍

**图 1：移动文字、硬字幕与主体保护。** 参考原版的人物带有马赛克，修复时仅取文字区域，并以手工保护区保留目标中的清晰人物。此图为 2 秒、24 帧的受控合成演示，关闭自动劣化检查；无损核验中选区外与保护区均为 0 像素改变。

![移动文字、硬字幕与主体保护演示](docs/images/dynamic-repair-demo.png)

**图 2：固定水印局部修补。** 仅替换左上角约 314 × 64 像素，其余画面保留目标。149 帧 FFV1 成品核验中，选区外 0 像素改变，原音频压缩流及解码 PCM 均保持一致。整体画面已作隐私处理，原始视频不随源码提供。

![固定水印修复前后对比](docs/images/local-repair-comparison.png)

## 软件构建

需要 Python 3.10+、Rust 1.92+ MSVC 工具链、Visual Studio C++ 构建工具与 Windows SDK。在项目根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe build_windows.py
```

输出为 `dist/VideoRepair-0.0.1/VideoRepair.exe`，分发时须携带整个目录。仅调试浏览器界面可运行 `.\.venv\Scripts\python.exe launcher.py`；前端无需 Node.js。Rust 构建细节见 [desktop/README.md](desktop/README.md)。

运行测试或生成 GitHub 源码包：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe tools/prepare_github.py
```

发布文件整理在 `dist/VideoRepair-0.0.1-release/`，包括 Windows 便携包和源码包，不含历史版本记录。源码包包含文档配图与许可，排除本机素材、任务数据、诊断和构建产物。4 项特定原始样例测试在缺少素材时自动跳过。

发布新版本时，同步修改 `version.py` 与 `desktop/Cargo.toml` / `Cargo.lock` 中的应用版本，构建后在本仓库 [Releases](https://github.com/n4na41/VideoRepair/releases) 发布 `v0.0.2` 这类正式标签并附便携包。仅提交代码、创建标签、保存草稿或发布预览版不会触发正式版更新提示。

## 软件问题

- **文字覆盖主体，而原版同位置只有马赛克：** 无法从这对素材准确恢复遮挡细节。保护区会保留目标，文字可能残留，应补充清晰对应素材。
- **自动分析或跟踪不准确：** 功能提供辅助建议，不是完整 OCR 或全视频检测。切镜、变速、遮挡、错位等情况应分段校准，劣化检查也可能误报或漏报。
- **要求选区外像素完全一致：** 使用 FFV1，并保持目标原尺寸、原帧率、逐行和方形像素。有损编码或输出变换可能改变选区外像素；音频原样保留需选择直接复制及兼容容器。
- **素材时间不足或音画不同步：** 首尾帧补齐不能恢复真实运动；变帧率输入会归一为恒定帧率。应核对素材覆盖、时间偏移与成品同步。
- **启动或导出失败：** 检查 WebView2、`backend` 是否完整、保存目录是否存在及文件是否重名；默认不会覆盖输入或已有输出。导出报告有未解决时段时，应检查文字残留。
- **无法检查更新或尚无正式版：** 网络不可用或 GitHub 限流时可稍后重试，也可直接访问 [发布页](https://github.com/n4na41/VideoRepair/releases)。普通检查使用缓存，手动检查最短间隔 60 秒；没有 Release 会单独提示。

问题反馈请使用仓库 [Issues](https://github.com/n4na41/VideoRepair/issues)，描述软件版本、操作步骤与报错；公开日志前请去除本机路径等私人信息。

## 版权声明

Copyright © 2026 **[n4na41](https://github.com/n4na41)**，保留所有权利。原始项目：[n4na41/VideoRepair](https://github.com/n4na41/VideoRepair)。

**禁止商业使用。欢迎非商业使用、学习、修改与分发，须注明“VideoRepair — 作者 n4na41”，并保留原始项目链接、版权声明和本许可。** 修改版本应注明修改内容，不得冒充官方版本，也不得移除非商业限制。

未经原作者事先书面授权，不得出售、收费分发、提供付费修复服务、集成到商业产品或服务，或用于其他商业项目及获利活动。完整条款见 [LICENSE](LICENSE)；第三方组件分别适用其原有许可，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。请使用具有相应权限的视频素材，并自行备份与核对处理结果。
