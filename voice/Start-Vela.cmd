@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Creating a local Python 3.12 environment for Vela...
  py -3.12 -m venv .venv || goto :failed
)
if not exist ".venv\vela-0.1.0-ready" (
  ".venv\Scripts\python.exe" -m pip install --only-binary=:all: -r requirements.txt || goto :failed
  ".venv\Scripts\python.exe" -m unittest discover -s tests -q || goto :failed
  echo ready> ".venv\vela-0.1.0-ready"
)
".venv\Scripts\python.exe" -m vela || goto :failed
exit /b 0
:failed
echo Vela could not start. Check Python 3.12 and the steps in README.md.
pause
exit /b 1
