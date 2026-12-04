@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "NoDefaultCurrentDirectoryInExePath=1"
set "REQUIRE_UI_PROBE=0"
if /I "%~1"=="--release" (
    set "REQUIRE_UI_PROBE=1"
) else if not "%~1"=="" (
    >&2 echo Usage: build_windows.bat [--release]
    exit /b 1
)
if not "%~2"=="" (
    >&2 echo Usage: build_windows.bat [--release]
    exit /b 1
)
pushd "%~dp0.." || exit /b 1

call :build
if errorlevel 1 (
    popd
    exit /b 1
)
popd
exit /b 0

:build
python.exe -I -c "from importlib.metadata import version; import qrcode; from PIL import Image; import PySide6.QtWidgets; version('PyInstaller')"
if errorlevel 1 (
    >&2 echo Activate the Python environment with the project requirements and PyInstaller installed.
    exit /b 1
)

rem Keep Conda's Tcl/Tk DLLs and their scripts in the same Python environment.
for /f "delims=" %%P in ('python.exe -I -c "import sys; print(sys.prefix)"') do set "BUILD_PYTHON_PREFIX=%%P"
if exist "%BUILD_PYTHON_PREFIX%\Library\bin\." set "PATH=%BUILD_PYTHON_PREFIX%\Library\bin;%PATH%"

set "ADB_SOURCE=platform-tools"
if not exist "%ADB_SOURCE%\adb.exe" set "ADB_SOURCE=platform-tools\platform-tools-windows"
for %%F in (adb.exe AdbWinApi.dll AdbWinUsbApi.dll) do (
    if not exist "%ADB_SOURCE%\%%F" (
        >&2 echo Missing %ADB_SOURCE%\%%F. Install Android SDK Platform-Tools before building.
        exit /b 1
    )
)

set "ADB_NOTICE="
if exist "%ADB_SOURCE%\NOTICE.txt" set "ADB_NOTICE=--add-data "%ADB_SOURCE%\NOTICE.txt:platform-tools""

set "UI_PROBE="
if exist "build\android\BossApplyUiProbe.apk" set "UI_PROBE=--add-data "build\android\BossApplyUiProbe.apk:android-probe""
if "%REQUIRE_UI_PROBE%"=="1" if not defined UI_PROBE (
    >&2 echo Missing build\android\BossApplyUiProbe.apk. Build the phone component before creating a complete release.
    exit /b 1
)

if not exist "build\android\BossApplyScrollGesture.jar" (
    >&2 echo Missing build\android\BossApplyScrollGesture.jar. Build the uniform scroll gesture tool before packaging.
    exit /b 1
)
if not exist "build\scroll-gesture-bundle\." mkdir "build\scroll-gesture-bundle"
copy /Y "build\android\BossApplyScrollGesture.jar" "build\scroll-gesture-bundle\ScrollGesture.jar" >nul
if errorlevel 1 exit /b 1

set "STAGING_DIR=build\release-windows"
python.exe -I -m PyInstaller --noconfirm --clean --noupx --onedir --windowed --name BossApply ^
    --icon "bossapply\assets\app_icon.ico" ^
    --distpath "%STAGING_DIR%" ^
    --exclude-module tkinter ^
    --exclude-module customtkinter ^
    --exclude-module PySide6.QtNetwork ^
    --exclude-module PySide6.QtQml ^
    --exclude-module PySide6.QtQuick ^
    --exclude-module PySide6.QtQuickWidgets ^
    --exclude-module PySide6.QtSql ^
    --exclude-module PySide6.QtOpenGL ^
    --exclude-module PySide6.QtOpenGLWidgets ^
    --exclude-module PySide6.QtPrintSupport ^
    --exclude-module PySide6.QtTest ^
    --exclude-module PySide6.QtXml ^
    --exclude-module PySide6.QtDBus ^
    --exclude-module PySide6.QtConcurrent ^
    --add-binary "%ADB_SOURCE%\adb.exe:platform-tools" ^
    --add-binary "%ADB_SOURCE%\AdbWinApi.dll:platform-tools" ^
    --add-binary "%ADB_SOURCE%\AdbWinUsbApi.dll:platform-tools" ^
    --add-data "build\scroll-gesture-bundle\ScrollGesture.jar:android-probe" ^
    --add-data "bossapply\analysis\ai_prompts.json:bossapply/analysis" ^
    --add-data "bossapply\assets\check.svg:bossapply/assets" ^
    --add-data "bossapply\assets\app_icon.ico:bossapply/assets" ^
    --add-data "bossapply\assets\app_icon.png:bossapply/assets" ^
    %ADB_NOTICE% %UI_PROBE% gui.py
if errorlevel 1 exit /b 1
if not exist "dist\." mkdir "dist"
if not exist "%STAGING_DIR%\BossApply\BossApply.exe" (
    >&2 echo Build output %STAGING_DIR%\BossApply\BossApply.exe is missing.
    exit /b 1
)
mkdir "%STAGING_DIR%\BossApply\local-ai\Ollama" 2>nul
mkdir "%STAGING_DIR%\BossApply\local-ai\OllamaModels" 2>nul
copy /Y "local-ai\README.md" "%STAGING_DIR%\BossApply\local-ai\README.md" >nul
copy /Y "local-ai\layout.json" "%STAGING_DIR%\BossApply\local-ai\layout.json" >nul
copy /Y "local-ai\Ollama\Start-Ollama.ps1" "%STAGING_DIR%\BossApply\local-ai\Ollama\Start-Ollama.ps1" >nul
copy /Y "local-ai\Ollama\Stop-Ollama.ps1" "%STAGING_DIR%\BossApply\local-ai\Ollama\Stop-Ollama.ps1" >nul
if exist "dist\BossApply-Windows.zip" del /F /Q "dist\BossApply-Windows.zip"
python.exe -I -c "import shutil; shutil.make_archive('dist/BossApply-Windows', 'zip', 'build/release-windows', 'BossApply')"
if errorlevel 1 exit /b 1
if not exist "dist\BossApply\." mkdir "dist\BossApply"
if exist "dist\BossApply\_internal" rmdir /S /Q "dist\BossApply\_internal"
if exist "dist\BossApply\BossApply.exe" del /F /Q "dist\BossApply\BossApply.exe"
xcopy /E /I /Y /Q "%STAGING_DIR%\BossApply\_internal" "dist\BossApply\_internal" >nul
if errorlevel 1 exit /b 1
copy /Y "%STAGING_DIR%\BossApply\BossApply.exe" "dist\BossApply\BossApply.exe" >nul
if errorlevel 1 exit /b 1
mkdir "dist\BossApply\local-ai\Ollama" 2>nul
mkdir "dist\BossApply\local-ai\OllamaModels" 2>nul
if not exist "dist\BossApply\local-ai\README.md" copy /Y "local-ai\README.md" "dist\BossApply\local-ai\README.md" >nul
if not exist "dist\BossApply\local-ai\layout.json" copy /Y "local-ai\layout.json" "dist\BossApply\local-ai\layout.json" >nul
if not exist "dist\BossApply\local-ai\Ollama\Start-Ollama.ps1" copy /Y "local-ai\Ollama\Start-Ollama.ps1" "dist\BossApply\local-ai\Ollama\Start-Ollama.ps1" >nul
if not exist "dist\BossApply\local-ai\Ollama\Stop-Ollama.ps1" copy /Y "local-ai\Ollama\Stop-Ollama.ps1" "dist\BossApply\local-ai\Ollama\Stop-Ollama.ps1" >nul
echo Build finished: dist\BossApply\ (local-ai preserved) and dist\BossApply-Windows.zip
exit /b 0
