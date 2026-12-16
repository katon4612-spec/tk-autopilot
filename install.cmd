@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ===== TK Autopilot 安装 =====
where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")
%PY% --version >nul 2>nul || (
  echo 没找到 Python。请先安装 Python 3.10 以上：winget install Python.Python.3.12
  echo 装完重新双击 install.cmd
  pause & exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo [1/4] 创建虚拟环境 .venv
  %PY% -m venv .venv || (echo 创建虚拟环境失败 & pause & exit /b 1)
)
echo [2/4] 安装 Python 依赖
".venv\Scripts\python.exe" -m pip install --upgrade pip -q
".venv\Scripts\python.exe" -m pip install -r requirements.txt -q || (echo 依赖安装失败，检查网络 & pause & exit /b 1)
echo [3/4] 安装浏览器内核（Chromium）
".venv\Scripts\python.exe" -m playwright install chromium
echo [4/4] 检查 ffmpeg
where ffmpeg >nul 2>nul || (
  echo 没有 ffmpeg，正在用 winget 安装（需要几分钟）
  winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
  echo ffmpeg 装好后要关掉这个窗口重新打开才生效
)
".venv\Scripts\python.exe" -m autopilot doctor
echo.
echo 安装完成。双击「启动面板.cmd」打开面板。
pause
