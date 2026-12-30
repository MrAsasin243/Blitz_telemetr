@echo off
setlocal
cd /d "%~dp0"
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat
if "%~1"=="" (
  echo Usage:
  echo   run_all.bat "DATA_3D_TANKS_ROOT" "OUTPUT_FOLDER"
  echo Example:
  echo   run_all.bat "D:\Game\Data\3d\Tanks" "D:\TankExports\All"
  pause
  exit /b 2
)
set ROOT=%~1
set OUT=%~2
if "%OUT%"=="" set OUT=output\all
python -m tank_exporter all --tanks-root "%ROOT%" --out "%OUT%"
pause
