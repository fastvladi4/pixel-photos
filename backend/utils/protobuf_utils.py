"""
Строгий кодек Protocol Buffers для внутреннего API Google Photos.

Главное отличие от старой версии: парсер НЕ пытается угадывать вложенные
сообщения. Любое length-delimited поле возвращается как сырые bytes.
Именно из-за эвристики "а вдруг это вложенное сообщение" старый парсер
портил 96-байтный ID загруженного файла (поле 2 ответа шага 3), и финализация
падала с ошибкой "At least one valid blueprint is required".
"""

from typing import Any, Dict, List, Tuple, Union

WIRE_VARINT = 0
WIRE_64BIT = 1
WIRE_LENGTH_DELIMITED = 2
WIRE_START_GROUP = 3
WIRE_END_GROUP = 4
WIRE_32BIT = 5


def _varint_bytes(value: int) -> bytes:
    """Кодирует неотрицательное целое как base-128 varint."""
    if value < 0:
        raise ValueError(f"Отрицательные значения не поддерживаются: {value}")
    result = bytearray()
    while value > 0x7F:
        result.append((value & 0x7F) | 0x80)
        value >>= 7
    result.append(value)
    return bytes(result)


def encode_protobuf_field(field_number: int, value: Any) -> bytes:
    """Кодирует одно поле protobuf.

    Поддерживаемые типы Python:
      int   -> varint (до 2^64-1)
      bool  -> varint 0/1
      str   -> length-delimited UTF-8
      bytes -> length-delimited сырые байты
      dict  -> вложенное сообщение (ключи - номера полей)
      list  -> повторяющиеся поля (каждый элемент кодируется отдельно)
    """
    field_number = int(field_number)
    if field_number <= 0:
        raise ValueError(f"Некорректный номер поля protobuf: {field_number}")

    if isinstance(value, bool):
        value = int(value)

    if isinstance(value, int):
        if value < 0 or value > 0xFFFFFFFFFFFFFFFF:
            raise ValueError(f"Значение {value} выходит за пределы uint64")
        key = _varint_bytes((field_number << 3) | WIRE_VARINT)
        return key + _varint_bytes(value)

    if isinstance(value, str):
        value_bytes = value.encode("utf-8")
        key = _varint_bytes((field_number << 3) | WIRE_LENGTH_DELIMITED)
        return key + _varint_bytes(len(value_bytes)) + value_bytes

    if isinstance(value, (bytes, bytearray, memoryview)):
        value_bytes = bytes(value)
        key = _varint_bytes((field_number << 3) | WIRE_LENGTH_DELIMITED)
        return key + _varint_bytes(len(value_bytes)) + value_bytes

    if isinstance(value, list):
        return b"".join(encode_protobuf_field(field_number, item) for item in value)

    if isinstance(value, dict):
        nested_message = b"".join(
            encode_protobuf_field(int(nested_field), nested_value)
            for nested_field, nested_value in value.items()
        )
        key = _varint_bytes((field_number << 3) | WIRE_LENGTH_DELIMITED)
        return key + _varint_bytes(len(nested_message)) + nested_message

    raise TypeError(f"Неподдерживаемый тип данных для protobuf: {type(value)!r}")


def generate_binary_protobuf(data_dict: Dict[Union[int, str], Any]) -> bytes:
    """Кодирует словарь {номер_поля: значение} в бинарный protobuf."""
    return b"".join(
        encode_protobuf_field(int(field), value)
        for field, value in data_dict.items()
    )


# ---------------------------------------------------------------------------
# Декодирование
# ---------------------------------------------------------------------------

def _read_varint(data: bytes, pos: int) -> Tuple[int, int]:
    """Читает varint, возвращает (значение, новая_позиция)."""
    result = 0
    shift = 0
    length = len(data)
    while True:
        if pos >= length:
            raise ValueError("Неожиданный конец данных при чтении varint")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            raise ValueError("Слишком длинный varint")


def parse_fields(data: bytes) -> List[Tuple[int, int, Any]]:
    """Разбирает protobuf на список полей (номер, wire_type, значение).

    length-delimited значения возвращаются как bytes БЕЗ рекурсивного разбора.
    Повторяющиеся поля сохраняются в порядке следования.
    """
    pos = 0
    fields: List[Tuple[int, int, Any]] = []
    length = len(data)

    while pos < length:
        key, pos = _read_varint(data, pos)
        field_number = key >> 3
        wire_type = key & 0x07

        if field_number == 0:
            raise ValueError("Некорректный номер поля 0")

        if wire_type == WIRE_VARINT:
            value, pos = _read_varint(data, pos)
            fields.append((field_number, wire_type, value))

        elif wire_type == WIRE_64BIT:
            if pos + 8 > length:
                raise ValueError("Обрезанное 64-битное поле")
            fields.append((field_number, wire_type, data[pos:pos + 8]))
            pos += 8

        elif wire_type == WIRE_LENGTH_DELIMITED:
            size, pos = _read_varint(data, pos)
            end = pos + size
            if end > length:
                raise ValueError("Обрезанное length-delimited поле")
            fields.append((field_number, wire_type, data[pos:end]))
            pos = end

        elif wire_type == WIRE_32BIT:
            if pos + 4 > length:
                raise ValueError("Обрезанное 32-битное поле")
            fields.append((field_number, wire_type, data[pos:pos + 4]))
            pos += 4

        elif wire_type == WIRE_START_GROUP:
            # Группы в наших сообщениях не встречаются; аккуратно пропускаем.
            depth = 1
            while depth > 0:
                if pos >= length:
                    raise ValueError("Незакрытая группа в protobuf")
                nested_key, pos = _read_varint(data, pos)
                nested_wire = nested_key & 0x07
                if nested_wire == WIRE_START_GROUP:
                    depth += 1
                elif nested_wire == WIRE_END_GROUP:
                    depth -= 1
                elif nested_wire == WIRE_VARINT:
                    _, pos = _read_varint(data, pos)
                elif nested_wire == WIRE_64BIT:
                    pos += 8
                elif nested_wire == WIRE_LENGTH_DELIMITED:
                    nested_size, pos = _read_varint(data, pos)
                    pos += nested_size
                elif nested_wire == WIRE_32BIT:
                    pos += 4
                else:
                    raise ValueError(f"Неизвестный wire_type {nested_wire} в группе")
            if pos > length:
                raise ValueError("Обрезанная группа в protobuf")

        else:
            raise ValueError(f"Некорректный wire_type {wire_type} у поля {field_number}")

    return fields


def parse_protobuf(data: bytes) -> Dict[int, Any]:
    """Возвращает {номер_поля: последнее_значение} (bytes для строк/вложенных).

    Для повторяющихся полей используйте parse_fields().
    """
    result: Dict[int, Any] = {}
    for field_number, _wire_type, value in parse_fields(data):
        result[field_number] = value
    return result


def parse_protobuf_all(data: bytes) -> Dict[int, List[Any]]:
    """Возвращает {номер_поля: [все значения]}."""
    result: Dict[int, List[Any]] = {}
    for field_number, _wire_type, value in parse_fields(data):
        result.setdefault(field_number, []).append(value)
    return result


def get_bytes_field(data: bytes, field_number: int, required: bool = True) -> bytes:
    """Возвращает сырые bytes указанного length-delimited поля."""
    for number, wire_type, value in parse_fields(data):
        if number == field_number and wire_type == WIRE_LENGTH_DELIMITED:
            return value
    if required:
        raise ValueError(f"Поле {field_number} (bytes) отсутствует в protobuf-ответе")
    return b""


def get_varint_field(data: bytes, field_number: int, default: Any = None) -> Any:
    for number, wire_type, value in parse_fields(data):
        if number == field_number and wire_type == WIRE_VARINT:
            return value
    return default


def describe_fields(data: bytes, max_bytes: int = 64) -> List[Dict[str, Any]]:
    """Человекочитаемое описание полей (для логов и диагностики)."""
    description = []
    try:
        fields = parse_fields(data)
    except Exception as exc:  # noqa: BLE001
        return [{"error": str(exc), "raw_prefix_hex": data[:max_bytes].hex()}]

    for number, wire_type, value in fields:
        item: Dict[str, Any] = {"field": number, "wire_type": wire_type}
        if isinstance(value, bytes):
            item["len"] = len(value)
            try:
                text = value.decode("utf-8")
                if text and all(ch.isprintable() or ch in "\r\n\t" for ch in text):
                    item["utf8"] = text[:max_bytes]
            except UnicodeDecodeError:
                pass
            item["hex"] = value[:max_bytes].hex()
        else:
            item["value"] = value
        description.append(item)
    return description
