@echo off
setlocal
cd /d "%~dp0"
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat
if "%~1"=="" (
  echo Usage:
  echo   run_single.bat "FULL_PATH_TO_TANK_SC2" "OUTPUT_FOLDER" "DATA_3D_TANKS_ROOT"
  echo Example:
  echo   run_single.bat "D:\Game\Data\3d\Tanks\USSR\Object_140.sc2" "D:\TankExports\Object_140" "D:\Game\Data\3d\Tanks"
  pause
  exit /b 2
)
set TANK=%~1
set OUT=%~2
set ROOT=%~3
if "%OUT%"=="" set OUT=output\single
if "%ROOT%"=="" (
  python -m tank_exporter single --tank "%TANK%" --out "%OUT%"
) else (
  python -m tank_exporter single --tank "%TANK%" --tanks-root "%ROOT%" --out "%OUT%"
)
pause
