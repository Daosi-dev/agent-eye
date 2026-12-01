@echo off
setlocal EnableExtensions

title Agent-Eye (antigravity-human-control) Installer

set "SCRIPT_DIR=%~dp0"
set "PS_SCRIPT=%SCRIPT_DIR%install.ps1"

if not exist "%PS_SCRIPT%" (
    echo [ERROR] Could not find install.ps1 next to install.bat:
    echo         "%PS_SCRIPT%"
    if not defined AGY_NO_PAUSE (
        echo.
        pause
    )
    exit /b 1
)

set "PS_EXE=powershell.exe"
where powershell.exe >nul 2>&1
if errorlevel 1 (
    where pwsh.exe >nul 2>&1
    if errorlevel 1 (
        echo [ERROR] PowerShell was not found on this machine.
        echo Please install Windows PowerShell or PowerShell 7 and try again.
        if not defined AGY_NO_PAUSE (
            echo.
            pause
        )
        exit /b 1
    )
    set "PS_EXE=pwsh.exe"
)

echo Launching Agent-Eye Zero-Friction Installer...
echo.
"%PS_EXE%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%PS_SCRIPT%" %*
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] Installation exited with code %EXIT_CODE%.
    echo Please review the messages above for troubleshooting steps.
) else (
    echo.
    echo [OK] Agent-Eye installer completed successfully.
)

if not defined AGY_NO_PAUSE (
    echo.
    pause
)

exit /b %EXIT_CODE%
