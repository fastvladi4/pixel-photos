# 📱 Получение токена через mitmproxy + Android

## Что нужно

- ✅ Ваш Pixel 6 Pro (рутированный)
- ✅ Компьютер в той же Wi-Fi сети
- ✅ mitmproxy установлен на компьютере

---

## Установка mitmproxy на компьютере

### Windows:
```bash
# Установите через pip
pip install mitmproxy

# Или скачайте готовый бинарник:
# https://mitmproxy.org/downloads/
```

### Проверка установки:
```bash
mitmproxy --version
```

---

## Шаг 1: Запустите mitmweb на компьютере

```bash
# Запустите mitmweb (веб-интерфейс)
mitmweb --web-host 0.0.0.0 --web-port 8081 --listen-port 8080

# Или классический mitmproxy
mitmproxy -p 8080
```

**Должно показать:**
```
Web server listening at http://0.0.0.0:8081/
Proxy server listening at http://*:8080
```

**Откройте в браузере:** http://localhost:8081

---

## Шаг 2: Узнайте IP адрес компьютера

### Windows:
```bash
ipconfig | findstr "IPv4"
```

**Пример вывода:** `192.168.1.100`

Запомните этот IP!

---

## Шаг 3: Настройте proxy на Android

### На телефоне:

1. **Settings** → **Network & internet** → **Wi-Fi**
2. Долгое нажатие на вашу сеть
3. **Modify network** → **Advanced options**
4. **Proxy** → **Manual**
5. **Hostname:** `192.168.1.100` (IP вашего компьютера)
6. **Port:** `8080`
7. **Save**

---

## Шаг 4: Установите сертификат mitmproxy

### На телефоне откройте браузер:

1. Перейдите на: **http://mitm.it**
2. Нажмите на **Android**
3. Скачайте сертификат `mitmproxy-ca-cert.pem`

### Установите сертификат:

**Android 11+:**
```bash
# На компьютере через ADB (проще с root)
adb root
adb remount

# Копируем сертификат в системное хранилище
adb push ~/.mitmproxy/mitmproxy-ca-cert.cer /system/etc/security/cacerts/
```

**Или через настройки:**
1. Settings → Security → Encryption & credentials
2. Install a certificate → CA certificate
3. Выберите скачанный файл

---

## Шаг 5: Откройте Google Photos на телефоне

1. Откройте приложение **Google Photos**
2. Прокрутите ленту фотографий
3. Подождите 2-3 секунды

---

## Шаг 6: Найдите токен в mitmweb

### В браузере на компьютере (http://localhost:8081):

1. Вы увидите список всех запросов
2. В фильтре введите: **`photosdata`** или **`googleapis`**
3. Кликните на любой запрос к `photosdata-pa.googleapis.com`
4. Перейдите на вкладку **Request**
5. Найдите заголовок **Authorization:**
   ```
   Authorization: Bearer ya29.a0AfB_byD...
   ```
6. **Скопируйте токен** (всё после "Bearer ")

### Скриншот что искать:
```
GET https://photosdata-pa.googleapis.com/...
Headers:
  Host: photosdata-pa.googleapis.com
  Authorization: Bearer ya29.m.xxxxxx... ← ВОТ ЭТО!
  User-Agent: com.google.android.apps.photos/...
```

---

## Шаг 7: Сохраните токен

### На компьютере:
```bash
cd google_photos_uploader
python token_updater.py
```

Вставьте токен → Enter → Готово!

---

## Шаг 8: Отключите proxy

### На телефоне:
1. Settings → Wi-Fi
2. Modify network → Proxy → **None**

---

## Troubleshooting

### "SSL: CERTIFICATE_VERIFY_FAILED"
→ Сертификат не установлен. Повторите Шаг 4.

### "Connection refused"
→ Проверьте что mitmproxy запущен и IP адрес правильный.

### Приложение не работает с proxy
→ Google Photos может иметь certificate pinning. Попробуйте:
```bash
# Установите модуль обхода pinning (требует root)
adb shell su -c "magisk --install-module SSLUnpinning"
```

### Не видно запросов к googleapis
→ Прокрутите больше в приложении, загрузите новые фото.

---

## Быстрая команда (всё в одном)

```bash
# На компьютере
mitmweb --web-host 0.0.0.0 --web-port 8081 --listen-port 8080

# Получите IP
ipconfig | findstr "IPv4"

# На телефоне настройте proxy на этот IP:8080

# Откройте http://mitm.it и установите сертификат

# Откройте Google Photos и прокрутите

# В браузере откройте http://localhost:8081
# Найдите запросы к photosdata-pa.googleapis.com
# Скопируйте Authorization: Bearer токен
```

---

## Альтернатива: Logcat (если proxy не работает)

Иногда токены появляются в логах:

```bash
# На компьютере
adb logcat -c  # Очистить логи
adb logcat | grep -i "bearer\|authorization\|ya29"

# На телефоне откройте Google Photos

# Смотрите на вывод - может появиться токен
```

---

**После получения токена используйте `python token_updater.py` для сохранения!**
