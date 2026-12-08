@echo off
setlocal
cd /d "%~dp0..\.."
for %%V in (3.12 3.13 3.11) do (
  py -%%V -c "import platform,struct,sys; sys.exit(0 if struct.calcsize('P') == 8 and platform.machine().lower() in ('amd64','x86_64') else 1)" >nul 2>&1
  if not errorlevel 1 (
    py -%%V -m scripts.windows.source %*
    goto result
  )
)
python -c "import platform,sys,struct; sys.exit(0 if (3,11) <= sys.version_info[:2] < (3,14) and struct.calcsize('P') == 8 and platform.machine().lower() in ('amd64','x86_64') else 1)" >nul 2>&1
if errorlevel 1 goto missing
python -m scripts.windows.source %*
:result
if errorlevel 1 goto failed
exit /b 0
:missing
echo Installez Python 3.12 64 bits depuis python.org, puis relancez ce fichier.
:failed
echo Le lancement ou la construction a echoue. Le message ci-dessus donne la cause.
pause
exit /b 1
