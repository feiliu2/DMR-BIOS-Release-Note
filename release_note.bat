@echo off
rem Double-click this, or run:  release_note.bat 0038.D.09 0038.D.12
rem Syncs the whole ServerGen4 workspace, then writes the DMR BIOS release note
rem and opens it in the browser.
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8

if "%~1"=="" (
    echo Recent BIOS versions:
    python generate_bios_release_note.py --no-sync --list-labels 20
    echo.
    set /p FROMTAG="From version (e.g. 0038.D.09): "
    set /p TOTAG="To version   (e.g. 0038.D.12): "
) else (
    set "FROMTAG=%~1"
    set "TOTAG=%~2"
)

python generate_bios_release_note.py "%FROMTAG%" "%TOTAG%" || goto :failed

for /f "delims=" %%F in ('dir /b /o-d "DMR_BIOS_Release_Note_*.html"') do (
    start "" "%%F"
    goto :done
)

:done
echo.
pause
exit /b 0

:failed
echo.
echo FAILED - see the messages above.
pause
exit /b 1
