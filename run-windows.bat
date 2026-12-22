@echo off
rem Double-click to update the news and open the dashboard (Windows).
cd /d "%~dp0"
if not exist .venv ( py -3 -m venv .venv )
call .venv\Scripts\activate.bat
pip install -q -r requirements.txt
python archnews.py && start "" site\index.html
