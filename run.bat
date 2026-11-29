@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo 检查并安装依赖...
python -m pip install -r requirements.txt

python main.py
pause
