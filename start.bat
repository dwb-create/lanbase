@echo off
cd /d "%~dp0"
python -c "import pystray, PIL" 2>nul || python -m pip install --quiet pystray pillow
python lanbase.py
pause