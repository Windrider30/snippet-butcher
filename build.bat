@echo off
setlocal EnableDelayedExpansion
title Snippet Butcher — Build Script
echo.
echo  ===================================================
echo   SNIPPET BUTCHER — Build Script
echo   The Grumpy Marketer
echo  ===================================================
echo.

:: ----------------------------------------------------------------
:: 1. Find Python
:: ----------------------------------------------------------------
set PYTHON=

:: Try py launcher first (most reliable on Windows)
where py >nul 2>&1
if not errorlevel 1 (
    set PYTHON=py
    goto :found_python
)

:: Try python on PATH
where python >nul 2>&1
if not errorlevel 1 (
    set PYTHON=python
    goto :found_python
)

:: Try common install locations (3.12 → 3.10)
for %%V in (312 311 310) do (
    for %%R in (
        "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
        "%APPDATA%\Python\Python%%V\python.exe"
        "C:\Python%%V\python.exe"
        "C:\Program Files\Python%%V\python.exe"
    ) do (
        if exist %%R (
            set PYTHON=%%~R
            goto :found_python
        )
    )
)

echo [ERROR] Could not find Python 3.10+.
echo.
echo  Fix options:
echo   A) Install Python from python.org and make sure to tick
echo      "Add Python to PATH" during install, then re-run this script.
echo   B) Edit this build.bat and set PYTHON= to the full path of your
echo      python.exe on line ~30.
echo.
pause
exit /b 1

:found_python
echo [OK] Python found: %PYTHON%
echo.

:: ----------------------------------------------------------------
:: 2. Verify Python version is 3.10+
:: ----------------------------------------------------------------
%PYTHON% -c "import sys; assert sys.version_info >= (3,10), 'Need 3.10+'" 2>nul
if errorlevel 1 (
    echo [ERROR] Python 3.10 or newer required.
    pause
    exit /b 1
)

:: ----------------------------------------------------------------
:: 3. Install / upgrade pip dependencies
:: ----------------------------------------------------------------
echo [STEP 1/4] Installing Python dependencies...
%PYTHON% -m pip install --upgrade pip --quiet
%PYTHON% -m pip install -r requirements.txt --quiet
if errorlevel 1 (
    echo [ERROR] pip install failed. Check your internet connection.
    pause
    exit /b 1
)
echo [OK] Dependencies installed.
echo.

:: ----------------------------------------------------------------
:: 4. Download FFmpeg if missing
:: ----------------------------------------------------------------
if not exist "bin\ffmpeg.exe" (
    echo [STEP 2/4] FFmpeg not found — downloading now...
    echo  (This downloads ~70 MB. Grab a coffee.)
    echo.
    %PYTHON% setup_ffmpeg.py
    if errorlevel 1 (
        echo [ERROR] FFmpeg download failed.
        echo  You can manually place ffmpeg.exe and ffprobe.exe in the bin\ folder
        echo  and then re-run this script.
        pause
        exit /b 1
    )
    echo [OK] FFmpeg ready.
) else (
    echo [STEP 2/4] FFmpeg already in bin\ — skipping download.
)
echo.

:: ----------------------------------------------------------------
:: 5. Install PyInstaller if missing
:: ----------------------------------------------------------------
echo [STEP 3/4] Checking PyInstaller...
%PYTHON% -m pip show pyinstaller >nul 2>&1
if errorlevel 1 (
    echo  Installing PyInstaller...
    %PYTHON% -m pip install pyinstaller --quiet
    if errorlevel 1 (
        echo [ERROR] Could not install PyInstaller.
        pause
        exit /b 1
    )
)
echo [OK] PyInstaller ready.
echo.

:: ----------------------------------------------------------------
:: 6. Build the exe
:: ----------------------------------------------------------------
echo [STEP 4/4] Building SnippetButcher.exe ...
echo  (This takes 1-3 minutes. Do not close this window.)
echo.

%PYTHON% -m PyInstaller snippet_butcher.spec --clean --noconfirm

if errorlevel 1 (
    echo.
    echo [ERROR] PyInstaller build failed. See output above.
    pause
    exit /b 1
)

echo.
echo  ===================================================
echo   BUILD COMPLETE
echo   Your exe is at:  dist\SnippetButcher.exe
echo   Copy that single file anywhere and run it.
echo   Keep it next to a bin\ folder if you want to
echo   update ffmpeg without rebuilding.
echo  ===================================================
echo.
pause
