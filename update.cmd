@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ===== 更新 TK Autopilot =====
where git >nul 2>nul || (echo 没有 git：winget install Git.Git，装完重开窗口 & pause & exit /b 1)
git pull --ff-only || (echo 更新失败：可能你改过程序文件。自己的改动请放在 data\ 里 & pause & exit /b 1)
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt -q
) else (
  call install.cmd
)
echo 更新完成（data\ 里的账号、素材、设置都不受影响）。如果面板开着，退出后重新打开。
pause
