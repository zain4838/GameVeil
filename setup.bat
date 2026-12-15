@echo off
cd /d "%~dp0"
echo Setting up GameVeil...
py -3.11 -m venv .venv 2>nul || py -3.12 -m venv .venv 2>nul || python -m venv .venv
if not exist .venv\Scripts\python.exe (
  echo Python 3.11 or 3.12 was not found. Install it from python.org and run this again.
  pause & exit /b 1
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install --no-deps "nudenet>=3.4.2"
pip install -r requirements.txt
python -c "import onnxruntime as o; print('DirectML available:', 'DmlExecutionProvider' in o.get_available_providers())"
echo.
echo Done. Start your game in Borderless Windowed mode, then double-click run.bat
pause
