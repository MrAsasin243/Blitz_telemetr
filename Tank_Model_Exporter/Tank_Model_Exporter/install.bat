@echo off
setlocal
cd /d "%~dp0"
py -3 -m venv .venv
if errorlevel 1 goto error
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
if errorlevel 1 goto error
pip install -r requirements.txt
if errorlevel 1 goto error
echo.
echo Installation complete. Activate with: .venv\Scripts\activate
pause
exit /b 0
:error
echo Installation failed.
pause
exit /b 1
