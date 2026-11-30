@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY=python"
where py >nul 2>nul && set "PY=py -3"

if not exist "翻译包\翻译包.json" (
  echo [错误] 没找到 翻译包\翻译包.json
  echo 请先运行「一键导出翻译包」，把 JSON 翻完放回原处。
  pause
  exit /b 1
)
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo [错误] 没找到 Python，请先安装 Python 3（安装时勾选 Add Python to PATH）。
  pause
  exit /b 1
)

if not exist "mods" (
  echo [错误] 找不到 mods 文件夹。
  pause
  exit /b 1
)

echo 先预演，不改任何文件……
%PY% mod_l10n.py import "翻译包\翻译包.json" -o "mods" --dry-run
if errorlevel 1 (
  echo.
  echo [失败] 预演不通过，jar 没有被修改。
  pause
  exit /b 1
)

echo.
set /p OK=确认写入？会自动备份成 .bak（Y/N）: 
if /i not "%OK%"=="Y" (
  echo 已取消。
  pause
  exit /b 0
)

%PY% mod_l10n.py import "翻译包\翻译包.json" -o "mods" -y
if errorlevel 1 (
  echo.
  echo [失败] 写入出错，请把上面的提示发给我。
  pause
  exit /b 1
)

echo.
echo 完成！重启游戏即可看到中文。
pause
