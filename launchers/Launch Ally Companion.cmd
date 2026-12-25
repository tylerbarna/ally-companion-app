@echo off
setlocal EnableDelayedExpansion
set "ROOT=%~dp0.."
if not exist "%ROOT%\src\ally_companion\__main__.py" (
    echo.
    echo Ally Companion files were not found next to this launcher.
    echo If you opened this file directly inside a .zip preview, right-click the .zip file,
    echo choose "Extract All...", and run Launch Ally Companion.cmd from the extracted folder.
    echo.
    pause
    exit /b 1
)

set "PYTHONDONTWRITEBYTECODE=1"
rem Starts the app without this window, which closes at once.
set "START=%ROOT%\src\ally_companion\windowless.py"

:TRY_LAUNCH
where py >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
    if !ERRORLEVEL! EQU 0 (
        py -3 "%START%" %*
        set "RC=!ERRORLEVEL!"
        if !RC! NEQ 0 pause
        exit /b !RC!
    )
)

for %%P in (
    "python.exe"
    "%LOCALAPPDATA%\Microsoft\WinGet\Links\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
    "%ProgramFiles%\Python314\python.exe"
    "%ProgramFiles%\Python313\python.exe"
    "%ProgramFiles%\Python312\python.exe"
    "%ProgramFiles%\Python311\python.exe"
    "%ProgramFiles%\Python310\python.exe"
) do (
    "%%~P" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
    if !ERRORLEVEL! EQU 0 (
        "%%~P" "%START%" %*
        set "RC=!ERRORLEVEL!"
        if !RC! NEQ 0 pause
        exit /b !RC!
    )
)

for /d %%D in ("%LOCALAPPDATA%\Microsoft\WinGet\Packages\Python.Python.3.*") do (
    if exist "%%~fD\python.exe" (
        "%%~fD\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
        if !ERRORLEVEL! EQU 0 (
            "%%~fD\python.exe" "%START%" %*
            set "RC=!ERRORLEVEL!"
            if !RC! NEQ 0 pause
            exit /b !RC!
        )
    )
)

echo.
echo Python 3.10 or newer was not found on this Windows device.
echo.
where winget >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    choice /C YN /M "Press Y to install Python 3.12 automatically via winget now, or N for manual download options"
    if !ERRORLEVEL! EQU 1 (
        echo.
        echo Installing Python 3.12 via winget...
        winget install -e --id Python.Python.3.12 --source winget --scope user --accept-package-agreements --accept-source-agreements
        if !ERRORLEVEL! EQU 0 (
            echo Python 3.12 installed. Launching Ally Companion...
            goto TRY_LAUNCH
        )
    )
)

echo Install Python 3.10+ with either option:
echo   1. Download the official installer from https://www.python.org/downloads/
echo      (Check "Add python.exe to PATH" on the first screen)
echo   2. Or open PowerShell and run: winget install -e --id Python.Python.3.12 --source winget
echo.
pause
exit /b 1
