@echo off
chcp 936 >nul
cd /d "%~dp0"
rem 局域网共享启动（同事用 http://你的IP:8765 访问）
rem 只想本机用：把下面的 0.0.0.0 改成 127.0.0.1
python app.py --host 0.0.0.0 --port 8765
pause
