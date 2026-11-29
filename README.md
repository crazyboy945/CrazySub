# CrazySub — 本地字幕提取与翻译工具

从视频/音频文件中**提取字幕并翻译成中文**的桌面 GUI 工具，支持批量处理。翻译可调用本机 Ollama 大模型，或任意 OpenAI 兼容 API（OpenAI / DeepSeek / 通义 / Moonshot / vLLM / LocalAI 等），全程可控。

- **内嵌字幕优先**：视频里已封装字幕轨时直接提取，跳过语音识别，又快又准；没有字幕轨才回退到 Whisper 语音识别。
- **本地优先**：Ollama 模型离线运行，Whisper 模型优先读本地缓存，断网也能用。
- **批量处理**：添加多个文件或整个文件夹，后台队列逐个处理，随时可停止。
- **多模型**：可配置多个翻译模型，主界面下拉框即时切换。

## 功能特性

| 能力 | 说明 |
|---|---|
| 字幕来源 | 优先提取视频内嵌字幕轨（SRT / ASS / SSA / WebVTT / mov_text），跳过 PGS 等图像字幕；无字幕轨时用 faster-whisper 语音识别 |
| 语音识别 | faster-whisper（`small` / `medium` / `large-v3` 等），支持 CPU / CUDA，VAD 静音过滤 |
| 翻译后端 | Ollama（`/api/chat`）或 OpenAI 兼容 API（`/chat/completions`），可配置多个 |
| 翻译健壮性 | 分批翻译 + 编号解析，失败自动重试；译文条数与原文严格对齐，时间轴完全复用 |
| 输出格式 | 双语、仅原文、仅译文、三者全出（SRT） |
| 其他 | 术语表、批量文件夹导入、实时进度与日志、配置持久化 |

## 快速开始

### 方式一：macOS 可执行文件（推荐）

下载预编译的 `字幕翻译工具.app`（见 Releases），双击即可启动。首次运行无需安装 Python 或依赖。

> 注意：`.app` 为 arm64 架构，仅适用于 Apple Silicon Mac。

### 方式二：源码运行

需要 Python 3.9+。

```bash
git clone https://github.com/crazyboy945/CrazySub.git
cd CrazySub
python3 -m pip install -r requirements.txt
python3 main.py
```

Windows 用户可双击 `run.bat`，macOS / Linux 可运行 `./run.sh`（会自动安装依赖）。

## 使用流程

1. 准备翻译模型（见下一节），确保能连上。
2. 启动程序，主界面顶部选择翻译模型，可点「测试连接」验证。
3. 点「添加文件…」或「添加文件夹…」导入音视频（支持 `.mp4 .mkv .mov .avi .webm .mp3 .wav .m4a` 等）。
4. 如需改字幕来源、语言、输出格式、术语表等，点「配置…」打开设置对话框。
5. 点「开始处理」，日志区会实时显示进度，需要时可点「停止」。
6. 生成的 `.srt` 文件默认放在源文件同目录，或在配置里指定输出目录。

## 翻译模型配置

点主界面的「配置…」→「翻译模型（支持多个）」页，左侧列表可增删模型，右侧编辑参数，改完点「保存」生效。

### Ollama（本地离线）

先在本机拉取并启动模型：

```bash
ollama run maternion/hy-mt2:1.8b
```

在配置中填写：

| 字段 | 值 |
|---|---|
| 类型 | `ollama` |
| API 地址 | `http://127.0.0.1:11434` |
| 模型名 | `maternion/hy-mt2:1.8b` |

> Ollama 里实际安装的模型名必须与这里一致，程序启动时会校验，名字对不上会直接报错并列出已安装模型。显存不足可改用 `1.8b`，资源充足可用 `7b`。

### OpenAI 兼容 API

支持任何提供 `/chat/completions` 的服务。填写：

| 字段 | 示例 |
|---|---|
| 类型 | `openai` |
| API 地址 | `https://api.openai.com/v1`（DeepSeek 为 `https://api.deepseek.com/v1`） |
| 模型名 | `gpt-4o-mini` / `deepseek-chat` 等 |
| API Key | 你的密钥 |

地址填到 `/v1` 即可，程序会自动拼接 `/models` 和 `/chat/completions`，并带上 `Bearer` 认证头。

> 这类 API 会把字幕文本发送到第三方服务，请按你对内容隐私的要求选择。

## 通用设置

| 配置项 | 说明 |
|---|---|
| 优先使用内嵌字幕 | 默认开启。关闭后强制走语音识别 |
| 语音模型 / 设备 / 计算精度 | 无 GPU 建议 `cpu` + `int8`；有 NVIDIA 显卡可用 `cuda` + `float16` |
| 源语言 / 目标语言 | 源语言选 `auto` 自动检测；目标语言默认 `zh-CN` |
| 输出格式 | `bilingual`（默认）/ `source` / `translation` / `all` |
| 输出目录 | 留空则写入源文件目录 |
| 术语表 | 每行一条「原词=译词」，强制统一专有名词译法 |
| 启用翻译 | 关闭则只生成原文 SRT |
| VAD 静音过滤 | 语音识别时过滤静音段 |

## 输出文件

按 `output_mode` 生成，文件名后缀如下：

| 模式 | 生成文件 |
|---|---|
| `source` | `xxx.src.srt` — 仅原文 |
| `translation` | `xxx.trans.srt` — 仅译文 |
| `bilingual`（默认） | `xxx.bilingual.srt` — 原文 + 译文两行 |
| `all` | 以上三个文件全部生成 |

## 常见问题

**音频解码报 `open() got an unexpected keyword argument 'metadata_errors'`**
PyAV 19 移除了该参数，但 faster-whisper 1.2.1 仍在使用。`requirements.txt` 已锁定 `av<19`，源码运行请先装好依赖；若被其他操作升级到 19.x，执行 `pip install "av<19"` 降级。

**每次运行都重新下载语音模型**
程序已改为本地缓存优先：先尝试离线加载 `~/.cache/huggingface/hub` 中已缓存的模型，仅缓存不存在时才下载。首次下载完成后即可复用。

**翻译出来和原文一样 / 显示「未翻译」**
检查翻译模型名是否正确、服务是否可达。旧版本失败时会静默回退成原文，当前版本会在日志里明确报错和失败条数。

**配置文件在哪**
- 源码运行：项目目录下的 `config.json`
- 打包运行：`~/.subtitle_translator/config.json`

仓库中的 `config.example.json` 是无敏感信息的示例，可直接复制为 `config.json` 修改。

## 项目结构

```
.
├── main.py              # GUI 主界面、配置对话框、批量调度
├── engine.py            # 字幕提取、语音识别、翻译、SRT 生成
├── config.json          # 运行时配置（不入库）
├── config.example.json  # 配置示例
├── requirements.txt     # Python 依赖
├── run.sh / run.bat     # 源码启动脚本
├── build.spec           # PyInstaller 打包配置
└── build.sh             # macOS 一键打包脚本
```

## 重新打包（macOS）

```bash
python3 -m pip install pyinstaller
./build.sh
```

产物在 `dist/字幕翻译工具.app`。重新打包前若 PyInstaller 因清理旧目录触发系统确认，可先把旧的 `dist/字幕翻译工具.app` 移到别处再构建。

## 许可

仅供个人学习与使用。
