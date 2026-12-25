# Авторы и благодарности

- **jwadow** (Max Jwadow) — [github.com/jwadow](https://github.com/jwadow) — автор идеи и первых
  прототипов загрузки в Google Photos через внутренний API: исходные скрипты и исследования
  (`main (3).py`, `files/`, захваченный protobuf финализации), с которых начался проект.
- **fastvladi4** — [github.com/fastvladi4](https://github.com/fastvladi4) — ПК-версия проекта:
  веб-интерфейс на Material Design 3, вход через браузер (Embedded Setup → `auth_data`),
  многопоточная загрузка, альбомы, архив/избранное, ZIP-архивы, нативные диалоги Windows,
  тесты и документация.
- **xob0t** — [github.com/xob0t](https://github.com/xob0t) — библиотека
  [gpmc](https://github.com/xob0t/gpmc) (MIT), используемая как движок загрузки во внутренний
  API Google Photos; протокол получения `auth_data` через Embedded Setup описан в проектах
  [gotohp](https://github.com/xob0t/gotohp) и [PhotosBackup](https://github.com/g8row/PhotosBackup).

Спасибо всем, кто сделал этот проект возможным.
