@echo off
setlocal
cd /d "%~dp0"
set "PY=python"
python -c "from PIL import Image, ImageFont" >nul 2>&1
if errorlevel 1 (
    set "PY=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
)
"%PY%" -B -X utf8 scripts\generate_previews.py --readme %*
if errorlevel 1 (
    echo Wymagany jest Python 3.11+ i Pillow. Uruchom python -m pip install -r scripts/requirements.txt
    pause
    exit /b 1
)
if not defined PREVIEW_NO_OPEN start "" "%CD%\previews"
