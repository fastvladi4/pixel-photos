@echo off
REM Скрипт запуска Google Photos Uploader для Windows

echo ========================================
echo Google Photos Uploader - Starting...
echo ========================================
echo.

REM Проверка наличия Python
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python не найден! Установите Python 3.7+
    pause
    exit /b 1
)

REM Проверка виртуального окружения
if not exist "venv\" (
    echo [INFO] Создание виртуального окружения...
    python -m venv venv
    if %errorlevel% neq 0 (
        echo [ERROR] Не удалось создать виртуальное окружение
        pause
        exit /b 1
    )
)

REM Активация виртуального окружения
echo [INFO] Активация виртуального окружения...
call venv\Scripts\activate.bat

REM Установка зависимостей
if not exist "venv\Lib\site-packages\gpmc\" (
    echo [INFO] Установка зависимостей...
    pip install -r requirements.txt
    if %errorlevel% neq 0 (
        echo [ERROR] Не удалось установить зависимости
        pause
        exit /b 1
    )
)

REM Создание необходимых директорий
if not exist "data\" mkdir data
if not exist "logs\" mkdir logs

REM Запуск приложения
echo.
echo ========================================
echo Starting Flask server...
echo ========================================
echo.
echo Open your browser and go to:
echo http://localhost:5000
echo.
echo Press Ctrl+C to stop the server
echo ========================================
echo.

python app.py

pause
