@echo off
setlocal
cd /d "%~dp0"

echo ========================================================
echo  Compilando CustomMusicPlayer para Windows...
echo ========================================================

python -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Fallo la instalacion de requirements.txt
    pause
    exit /b 1
)

python -m pip show pyinstaller >nul 2>&1
if errorlevel 1 (
    echo Instalando PyInstaller...
    python -m pip install pyinstaller
    if errorlevel 1 (
        echo [ERROR] No se pudo instalar PyInstaller
        pause
        exit /b 1
    )
)

python -m PyInstaller --noconfirm CustomMusicPlayer.spec
if errorlevel 1 (
    echo [ERROR] Fallo la compilacion con PyInstaller
    pause
    exit /b 1
)

echo ========================================================
echo  Compilacion finalizada exitosamente.
echo  Ejecutable unico listo en: dist\CustomMusicPlayer.exe
echo ========================================================
pause
