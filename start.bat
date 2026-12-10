@echo off
cd /d "%~dp0"

rem Where ComfyUI is installed (the folder with main.py). Change it here, or set COMFY_DIR before running.
if not defined COMFY_DIR set "COMFY_DIR=C:\ComfyUI\Comfy\ComfyUI"
rem Port ComfyUI should use. Keep it the same as COMFY_URL in .env.
if not defined COMFY_PORT set "COMFY_PORT=8188"

rem --- start ComfyUI in its own window if it is not already running ---
rem Also look on the ports Comfy Desktop uses, so we never start a second ComfyUI next to it
rem (two copies fight over the GPU memory and ComfyUI's database).
for %%P in (%COMFY_PORT% 8188 8189 8190 8191 8000) do (
  powershell -NoProfile -Command "try { $s = Invoke-RestMethod http://127.0.0.1:%%P/system_stats -TimeoutSec 2; if ($s.system) { exit 0 } else { exit 1 } } catch { exit 1 }"
  if not errorlevel 1 (
    echo ComfyUI is already running on port %%P. 3D Mania will find it there.
    goto app
  )
)
if not exist "%COMFY_DIR%\main.py" (
  echo.
  echo [!] ComfyUI was not found in "%COMFY_DIR%".
  echo     Edit COMFY_DIR at the top of start.bat, or start ComfyUI yourself ^(e.g. from Comfy Desktop^)
  echo     and put its address in .env as COMFY_URL. 3D Mania starts anyway and finds ComfyUI once it runs.
  echo.
  goto app
)
set "COMFY_PY=%COMFY_DIR%\.venv\Scripts\python.exe"
if not exist "%COMFY_PY%" set "COMFY_PY=%COMFY_DIR%\..\python_embeded\python.exe"
if not exist "%COMFY_PY%" set "COMFY_PY=python"
echo Starting ComfyUI on port %COMFY_PORT% (its own window; first start can take a minute)...
start "ComfyUI" /d "%COMFY_DIR%" "%COMFY_PY%" main.py --listen 127.0.0.1 --port %COMFY_PORT% --disable-auto-launch

:app
echo Starting 3D Mania at http://127.0.0.1:7860  (close this window to stop)
".venv\Scripts\python.exe" app.py
pause
