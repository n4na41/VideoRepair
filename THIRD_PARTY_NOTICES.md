# 第三方组件说明

VideoRepair 使用以下第三方组件。本项目原创部分的非商业使用与署名条款见 [LICENSE](LICENSE)；第三方组件分别适用各自许可证，本项目的非商业限制不改变这些组件原有的许可。本文件提供组件来源与分发注意事项，不替代各组件随附的完整许可证。

| 组件 | 用途 | 项目与许可来源 |
| --- | --- | --- |
| Python | 本地处理引擎运行时 | [Python](https://www.python.org/)，PSF License；便携包保留打包工具收集的运行时许可文件 |
| FastAPI / Pydantic | 本机 API 与输入校验 | [FastAPI](https://github.com/fastapi/fastapi)、[Pydantic](https://github.com/pydantic/pydantic)，MIT |
| Starlette | ASGI 与响应处理 | [Starlette](https://github.com/Kludex/starlette)，BSD-3-Clause |
| Uvicorn | 本机 HTTP 服务 | [Uvicorn](https://github.com/Kludex/uvicorn)，BSD-3-Clause |
| python-multipart | 素材上传解析 | [python-multipart](https://github.com/Kludex/python-multipart)，Apache-2.0 |
| NumPy | 像素数组与数值处理 | [NumPy](https://github.com/numpy/numpy)，BSD-3-Clause，附带库见其许可文件 |
| OpenCV / opencv-python-headless | 视频解码、图像变换与匹配 | [OpenCV](https://opencv.org/license/)、[opencv-python](https://github.com/opencv/opencv-python)，按实际版本及 wheel 随附许可文件分发 |
| imageio-ffmpeg | 提供 FFmpeg 可执行文件路径 | [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg)，封装层 BSD-2-Clause；其 FFmpeg 二进制具有独立许可 |
| FFmpeg 及编解码器 | 媒体编码、复用与音频处理 | [FFmpeg legal](https://ffmpeg.org/legal.html)，许可取决于实际构建配置及启用组件 |
| wry / tao | Rust WebView 与窗口宿主 | [wry](https://github.com/tauri-apps/wry)、[tao](https://github.com/tauri-apps/tao)，Apache-2.0 OR MIT |
| rfd | 原生文件与目录对话框 | [rfd](https://github.com/PolyMeilex/rfd)，MIT |
| serde / serde_json | Rust JSON 与序列化 | [serde](https://github.com/serde-rs/serde)、[serde_json](https://github.com/serde-rs/json)，Apache-2.0 OR MIT |
| url | Rust URL 解析 | [rust-url](https://github.com/servo/rust-url)，Apache-2.0 OR MIT |
| windows-sys | Windows 系统 API | [windows-rs](https://github.com/microsoft/windows-rs)，Apache-2.0 OR MIT |
| Microsoft Edge WebView2 Runtime | Windows 页面渲染运行时 | [WebView2](https://developer.microsoft.com/microsoft-edge/webview2/)，按 Microsoft 相应条款使用；本项目使用系统已安装的运行时 |

测试、演示与构建工具另使用 pytest、HTTPX、Pillow 和 PyInstaller；这些工具不作为应用功能的一部分自动安装到用户系统。直接依赖清单见 `requirements*.txt` 和 `desktop/Cargo.toml`，Rust 传递依赖版本见 `desktop/Cargo.lock`。

对外分发便携包时，应保留后台目录内收集的 `.dist-info`、`LICENSE`、`COPYING` 及相关第三方通知。PyInstaller 自动收集不能代替对实际分发内容的许可核对。特别是 FFmpeg 的编译选项会改变适用许可；可执行 `ffmpeg -version` 和 `ffmpeg -L` 查看实际二进制信息，并按适用许可提供对应通知、完整许可文本及源码取得方式。

两张 README 配图由本项目用户指定用于介绍，原始输入视频未随源码分发。处理其他素材及对外发布结果时，应使用具有相应使用和传播权限的内容。
