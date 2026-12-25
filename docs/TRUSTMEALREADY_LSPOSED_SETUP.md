# 🔧 Настройка TrustMeAlready в LSPosed для перехвата Google Photos

## Шаг 1: Настройте TrustMeAlready в LSPosed

### На телефоне:

1. **Откройте LSPosed Manager**

2. **Модули → TrustMeAlready:**
   - Убедитесь что модуль **включён** (галочка стоит)

3. **Настройте область действия:**
   - Нажмите на **TrustMeAlready**
   - Внизу выберите вкладку **Scope** (Область действия)
   - Нажмите **+** (добавить приложение)
   - Найдите и отметьте:
     - **Google Photos** (com.google.android.apps.photos)
     - **System Framework** (android) - рекомендуется для глобальной работы

4. **Сохраните и перезагрузите телефон!**

---

## Шаг 2: Установите сертификат mitmproxy

### На компьютере:

```powershell
# Отправьте сертификат на телефон
adb push $env:USERPROFILE\.mitmproxy\mitmproxy-ca-cert.pem /sdcard/Download/mitmproxy.crt
```

### На телефоне:

1. Settings → Security → Install certificate → CA certificate
2. Найдите Downloads → mitmproxy.crt
3. Установите (дайте имя: mitmproxy)

---

## Шаг 3: Настройте proxy

### Узнайте IP компьютера:

```powershell
ipconfig | findstr IPv4
```

### На телефоне:

1. Settings → Wi-Fi → Long press на вашу сеть
2. Modify network → Advanced
3. Proxy: Manual
4. Hostname: ВАШ_IP (например 192.168.1.100)
5. Port: 8080

---

## Шаг 4: Запустите mitmweb и получите токен

```bash
# На компьютере
mitmweb --web-host 0.0.0.0 --web-port 8081 --listen-port 8080

# Откройте http://localhost:8081
```

**На телефоне:**
- Откройте Google Photos
- Прокрутите фото

**В браузере (localhost:8081):**
- Найдите запросы к photosdata-pa.googleapis.com
- Скопируйте Authorization: Bearer токен

---

## 🆘 Troubleshooting

### Не видно запросов

1. Перезагрузили телефон после настройки LSPosed?
2. TrustMeAlready включён для Google Photos?
3. Сертификат установлен?
4. Proxy настроен правильно?

### Проверка:

```bash
# Откройте браузер на телефоне
# Зайдите на google.com
# Запросы должны появиться в mitmweb
```

Если браузер работает, но Google Photos нет:
- Добавьте System Framework в Scope
- Перезагрузите снова

---

## ✅ Быстрая команда

```bash
# Компьютер
mitmweb --web-host 0.0.0.0 --web-port 8081 --listen-port 8080

# Телефон: Settings → Wi-Fi → Proxy → Manual → IP:8080
# Телефон: Google Photos → прокрутите
# Браузер: localhost:8081 → найдите токен
# Сохраните: python token_updater.py
```
