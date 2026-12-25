"""
Формирование конфигурации Custom Uploader (`.sxcu`) для ShareX.

Формат полей соответствует ShareX.UploadersLib.CustomUploaderItem:
  - Version должен быть > 12.3.1 (используем синтаксис {json:...} из современных версий);
  - Body = MultipartFormData, FileFormName = file — файл отправляется в наш /api/upload;
  - URL берётся из поля `url` JSON-ответа, ошибки — из поля `error`.
"""


def build_custom_uploader(
    server_url: str = "http://127.0.0.1:5000",
    album: str = "",
    archive: bool = False,
    favorite: bool = False,
    name: str = "Pixel Photos",
) -> dict:
    """Возвращает словарь конфигурации ShareX Custom Uploader."""
    base = (server_url or "http://127.0.0.1:5000").strip().rstrip("/")
    if base.endswith("/api/upload"):
        base = base[:-len("/api/upload")]

    arguments = {
        "archive": "true" if archive else "false",
        "favorite": "true" if favorite else "false",
    }
    if album and album.strip():
        arguments["album_name"] = album.strip()

    return {
        "Version": "18.0.1",
        "Name": name or "Pixel Photos",
        "DestinationType": "ImageUploader, FileUploader",
        "RequestMethod": "POST",
        "RequestURL": f"{base}/api/upload",
        "Body": "MultipartFormData",
        "Arguments": arguments,
        "FileFormName": "file",
        "URL": "{json:url}",
        "ErrorMessage": "{json:error}",
    }
