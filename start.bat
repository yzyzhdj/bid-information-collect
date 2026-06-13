@echo off
cd /d E:\bid-information-collect
call .\venv\Scripts\activate.bat
python start_web.py > web.log 2>&1
