@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY=python"
where py >nul 2>nul && set "PY=py -3"

if not exist "mod_l10n.py" (
  echo [ERROR] mod_l10n.py not found in this folder.
  pause
  exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python 3.8+ not found.
  echo Install Python 3 from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH".
  pause
  exit /b 1
)

echo Dry run, nothing will be changed ...
%PY% mod_l10n.py autoapply --dry-run
if errorlevel 1 (
  echo.
  echo [FAILED] Dry run failed. Nothing was changed.
  pause
  exit /b 1
)
echo.
choice /c YN /n /m "Apply translations to mods now? [Y/N] "
if errorlevel 2 goto cancelled

%PY% mod_l10n.py autoapply
if errorlevel 1 (
  echo.
  echo [FAILED] See the message above.
  pause
  exit /b 1
)
echo.
echo Done. Restart Minecraft to see the Chinese text.
pause
exit /b 0

:cancelled
echo Cancelled.
pause
exit /b 0
