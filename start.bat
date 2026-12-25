@echo off
chcp 65001 >nul
setlocal
set "PYTHONUTF8=1"
cd /d "%~dp0"

echo ========================================
echo Pixel Photos - запуск
echo ========================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo [ОШИБКА] Python не найден! Установите Python 3.10+ и отметьте Add to PATH.
    pause
    exit /b 1
)

if not exist "venv\" (
    echo [INFO] Создание виртуального окружения venv...
    python -m venv venv
    if errorlevel 1 (
        echo [ОШИБКА] Не удалось создать виртуальное окружение
        pause
        exit /b 1
    )
)

if not exist "data\" mkdir data
if not exist "logs\" mkdir logs

set "NEED_PIP=0"
if not exist "venv\Lib\site-packages\gpmc\" set "NEED_PIP=1"
venv\Scripts\python.exe -c "import pystray, qrcode" >nul 2>nul
if errorlevel 1 set "NEED_PIP=1"

set "CUR_HASH="
for /f "usebackq delims=" %%H in (`powershell.exe -NoProfile -Command "(Get-FileHash -Algorithm SHA256 'requirements.txt').Hash"`) do set "CUR_HASH=%%H"
set "OLD_HASH="
if exist "data\requirements.sha256" set /p OLD_HASH=<"data\requirements.sha256"
if not "%CUR_HASH%"=="%OLD_HASH%" set "NEED_PIP=1"

if "%NEED_PIP%"=="1" (
    echo [INFO] Установка/обновление зависимостей из requirements.txt...
    venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt
    if errorlevel 1 (
        echo [ОШИБКА] Не удалось установить зависимости. Проверьте интернет и pip.
        pause
        exit /b 1
    )
    >"data\requirements.sha256" echo %CUR_HASH%
)

echo.
echo ========================================
echo Откройте в браузере: http://localhost:5000
echo Для остановки нажмите Ctrl+C в этом окне.
echo Для работы без окна и с иконкой в трее откройте Настройки, вкладку Система, кнопку фонового режима.
echo ========================================
echo.

venv\Scripts\python.exe app.py
if errorlevel 1 (
    echo.
    echo Сервер завершился с ошибкой — проверьте лог logs\app.log или сообщения выше.
    pause
)
