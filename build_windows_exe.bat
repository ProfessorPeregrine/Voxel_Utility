@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating project virtual environment...
    py -3 -m venv .venv
    if errorlevel 1 (
        echo Failed to create .venv. Install Python 3.9+ and ensure "py" is on PATH.
        pause
        exit /b 1
    )
)

call ".venv\Scripts\activate.bat"
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo Dependency installation failed.
    pause
    exit /b 1
)

python -m PyInstaller --noconfirm --clean VoxelWiFiUtility.spec
if errorlevel 1 (
    echo EXE build failed.
    pause
    exit /b 1
)

echo.
echo Build complete: dist\VoxelWiFiUtility\VoxelWiFiUtility.exe
echo Keep the entire VoxelWiFiUtility folder together when moving the app.
echo gx-converter must also be installed and available on the PC that runs the app.
echo This build is unsigned and may trigger Windows SmartScreen or antivirus warnings.
pause
