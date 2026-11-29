#!/usr/bin/env bash
# 打包成 macOS .app 可执行文件
# 用法：./build.sh
set -e
cd "$(dirname "$0")"

echo "检查 PyInstaller…"
python3 -c "import PyInstaller" 2>/dev/null || python3 -m pip install pyinstaller

echo "开始打包（首次构建需要几分钟）…"
python3 -m PyInstaller build.spec --noconfirm

echo ""
echo "打包完成！"
echo "  可执行文件：dist/字幕翻译工具.app"
echo "  体积：$(du -sh dist/字幕翻译工具.app | cut -f1)"
echo ""
echo "首次运行提示："
echo "  1. 双击 dist/字幕翻译工具.app 即可启动"
echo "  2. 视频若封装了字幕轨会自动提取，跳过语音识别（无需 Whisper 模型）"
echo "  3. 翻译模型在「配置…」中管理，支持 Ollama 与 OpenAI 兼容 API"
echo "  4. 配置保存在 ~/.subtitle_translator/config.json"
