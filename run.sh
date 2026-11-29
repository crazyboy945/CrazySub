#!/usr/bin/env bash
# macOS / Linux 启动脚本
set -e
cd "$(dirname "$0")"

echo "检查并安装依赖…"
python3 -m pip install -r requirements.txt

python3 main.py
