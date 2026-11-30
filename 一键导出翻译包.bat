@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY=python"
where py >nul 2>nul && set "PY=py -3"

if not exist "mod_l10n.py" (
  echo [错误] 找不到 mod_l10n.py，请把它和本脚本放在同一目录。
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
  echo 请把本脚本、mod_l10n.py 和 mods 放在同一个目录（整合包根目录）。
  pause
  exit /b 1
)

echo 正在扫描 mods 里可翻译的文本……
%PY% mod_l10n.py export "mods" -r -o "翻译包" --missing --format bundle
if errorlevel 1 (
  echo.
  echo [失败] 导出出错，请把上面的提示发给我。
  pause
  exit /b 1
)

echo.
echo 完成！把  翻译包\翻译包.json  上传到网页翻译。
if exist "翻译包" start "" "翻译包"
pause
