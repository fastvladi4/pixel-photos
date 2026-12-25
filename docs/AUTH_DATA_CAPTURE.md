# Одноразовое получение auth_data (запасные способы)

> Основной способ — вход через браузер прямо в приложении: кнопка «Выбрать аккаунт Google»
> на `http://localhost:5000` открывает `accounts.google.com/EmbeddedSetup`, приложение само
> забирает cookie `oauth_token` и сохраняет `auth_data`. Инструкции ниже нужны, только если
> автоматическое окно Chrome не сработало или вы хотите использовать телефон/эмулятор.

`auth_data` — строка вида:

```
androidId=...&app=com.google.android.apps.photos&client_sig=...&callerPkg=...&callerSig=...&device_country=ru&Email=...&google_play_services_version=...&lang=ru&oauth2_foreground=1&sdk_version=...&service=oauth2:https://www.googleapis.com/auth/photos.native&Token=...
```

Внутри `Token` — долгоживущий master token аккаунта. По нему ПК сам получает
access token (`ya29...`) через `android.googleapis.com/auth` и обновляет его при
истечении. После сохранения `auth_data` телефон/эмулятор больше не нужны.

## Вариант 1. Root-телефон + mitmproxy + TrustMeAlready (у вас уже настроено)

1. На ПК (из папки `google_photos_uploader`):
   ```bat
   venv\Scripts\mitmweb.exe -s tools\capture_auth_data.py --listen-port 8080 --web-port 8081
   ```
   Откроется веб-интерфейс mitmproxy на `http://localhost:8081`.
2. На телефоне:
   - proxy Wi-Fi: IP компьютера, порт `8080`;
   - сертификат mitmproxy установлен как CA;
   - в LSPosed включены TrustMeAlready для **Google Photos** и **System Framework**
     (см. `docs/TRUSTMEALREADY_LSPOSED_SETUP.md`).
3. В Google Photos выйдите из аккаунта и войдите снова (или очистите данные
   приложения Google Photos).
4. В трафике пройдёт POST-запрос с телом, содержащим `auth%2Fphotos.native`.
   Addon сам сохранит его в `data/auth_data.txt` и напишет в лог
   `auth_data перехвачена и сохранена`.
5. Остановите mitmproxy и отключите proxy на телефоне. Телефон больше не нужен.

Если addon не сработал, найдите в mitmweb запрос с телом, содержащим
`photos.native`, скопируйте тело запроса (начинается с `androidId=`) и вставьте
в поле «auth_data» на странице `http://localhost:5000/setup`.

## Вариант 2. Без root: ReVanced GmsCore + ReVanced Google Photos

1. Установите на устройство/эмулятор GmsCore и ReVanced Google Photos.
2. Подключите по ADB и запустите:
   ```bat
   venv\Scripts\python.exe tools\capture_adb_logcat.py
   ```
3. Войдите в аккаунт в Google Photos. Скрипт поймает строку
   `auth%2Fphotos.native` и сохранит `data/auth_data.txt`.

## Вариант 3. Вручную через HTTP Toolkit / Charles / mitmproxy

Найдите запрос к `android.googleapis.com/auth` или `www.googleapis.com/auth`
с телом, содержащим `photos.native` (или `plus.photos.readwrite` в старых
версиях Google Photos). Скопируйте тело целиком и вставьте на `/setup`.

## Проверка

```bat
venv\Scripts\python.exe probe.py --status
```

В статусе должно быть `"has_auth_data": true`, `"authenticated": true` и email
аккаунта.
