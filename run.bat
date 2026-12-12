@echo off
REM Double-click to run all checks from checks.json (Windows).
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
    python healthcheck.py -c checks.json
) else (
    py healthcheck.py -c checks.json
)
echo.
pause
