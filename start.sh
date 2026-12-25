#!/bin/bash
# Скрипт запуска Google Photos Uploader для Linux/Mac

echo "========================================"
echo "Google Photos Uploader - Starting..."
echo "========================================"
echo

# Проверка наличия Python
if ! command -v python3 &> /dev/null; then
    echo "[ERROR] Python3 не найден! Установите Python 3.7+"
    exit 1
fi

# Проверка виртуального окружения
if [ ! -d "venv" ]; then
    echo "[INFO] Создание виртуального окружения..."
    python3 -m venv venv
    if [ $? -ne 0 ]; then
        echo "[ERROR] Не удалось создать виртуальное окружение"
        exit 1
    fi
fi

# Активация виртуального окружения
echo "[INFO] Активация виртуального окружения..."
source venv/bin/activate

# Установка зависимостей
if [ ! -d "venv/lib/python3"*/"site-packages/gpmc" ]; then
    echo "[INFO] Установка зависимостей..."
    pip install -r requirements.txt
    if [ $? -ne 0 ]; then
        echo "[ERROR] Не удалось установить зависимости"
        exit 1
    fi
fi

# Создание необходимых директорий
mkdir -p data logs

# Запуск приложения
echo
echo "========================================"
echo "Starting Flask server..."
echo "========================================"
echo
echo "Open your browser and go to:"
echo "http://localhost:5000"
echo
echo "Press Ctrl+C to stop the server"
echo "========================================"
echo

python3 app.py
