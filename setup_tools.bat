@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Virtual environment not found. Run setup.bat first.
  pause
  exit /b 1
)
echo Installing PyTorch (CPU) and faiss for Model Manager tools...
.venv\Scripts\python.exe -m pip install -r requirements-tools.txt
if errorlevel 1 (
  echo Installation failed.
  pause
  exit /b 1
)
echo.
echo Done. Restart VoiceCraft (start.bat).
pause
