@echo off
cd /d "%~dp0"
echo Khoi dong Excel Local Lazy Server tai http://127.0.0.1:8787 ...
python -X utf8 local_server.py --host 127.0.0.1 --port 8787
pause
