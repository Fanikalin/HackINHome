from src.api import error

MESSAGES = {
    "not_an_object": "Набор данных должен быть JSON-объектом с ключами 'stock' (или 'free_stock') и 'requests'.",
    "missing_key": "Отсутствует обязательный ключ '{key}'.",
    "stock_not_object": "'stock' должен быть объектом «код материала: количество».",
    "free_stock_not_object": "'free_stock' должен быть объектом «код материала: количество».",
    "too_many_stock": "Слишком много материалов в 'stock'/'free_stock': {count} (максимум 100).",
    "invalid_stock_code": "Код материала в 'stock'/'free_stock' должен быть непустой строкой.",
    "invalid_stock_qty": "Остаток материала '{material}' должен быть целым числом >= 0.",
    "requests_not_list": "'requests' должен быть списком заявок.",
    "too_many_requests": "Слишком много заявок: {count} (максимум 500).",
    "request_not_object": "Заявка #{index} должна быть JSON-объектом.",
    "invalid_request_id": "Заявка #{index}: поле 'id' должно быть непустой строкой.",
    "duplicate_request_id": "Дублирующийся id заявки '{request_id}'.",
    "invalid_priority": "Заявка '{request_id}': поле 'priority' должно быть целым числом >= 1.",
    "items_not_object": "Заявка '{request_id}': поле 'items' должно быть объектом «код: количество».",
    "too_many_items": "Заявка '{request_id}': слишком много позиций — {count} (максимум 20).",
    "invalid_item_code": "Заявка '{request_id}': код материала должен быть непустой строкой.",
    "invalid_item_qty": "Заявка '{request_id}', материал '{material}': количество должно быть целым числом > 0.",
    "too_many_materials": "Слишком много уникальных материалов в наборе: {count} (максимум 100).",
    "no_dataset": "Набор данных не загружен. Сначала загрузите набор через POST /api/v1/upload.",
    "unknown_request": "Заявка '{request_id}' не найдена в загруженном наборе.",
    "no_reservation": "У заявки '{request_id}' нет активного резерва — отменять нечего.",
    "not_cancelled": "Заявка '{request_id}' не отменена — восстанавливать нечего.",
    "cannot_restore": "Нельзя восстановить резерв заявки '{request_id}': для неё не хватает материалов.",
    "no_data": "Не передан набор данных: ожидается JSON-объект с ключами 'stock' (или 'free_stock') и 'requests'.",
    "missing_request_id": "Укажите заявку в поле 'request_id'.",
    "invalid_action": "Неизвестное действие '{action}'.",
    "missing_request": "Не передана заявка в поле 'request'.",
    "new_invalid_id": "Новая заявка: поле 'id' должно быть непустой строкой.",
    "new_invalid_priority": "Новая заявка: поле 'priority' должно быть целым числом >= 1.",
    "new_invalid_items": "Новая заявка: поле 'items' должно быть объектом «код: количество».",
    "new_invalid_item_code": "Новая заявка: код материала должен быть непустой строкой.",
    "new_invalid_item_qty": "Новая заявка, материал '{material}': количество должно быть целым числом > 0.",
    "missing_code": "Укажите код ресурса в поле 'code'.",
    "missing_qty": "Количество ресурса должно быть целым числом >= 0.",
    "unknown_resource": "Ресурс '{code}' не найден в наборе данных.",
    "resource_code_taken": "Код '{code}' уже занят другим ресурсом.",
    "request_exists": "Заявка с id '{request_id}' уже существует.",
    "unknown_code": "Неизвестный код сообщения '{code}'.",
    "no_endpoint": "Не указан эндпоинт.",
    "invalid_file_path": "Некорректный путь к файлу.",
    "file_not_found": "Файл не найден.",
}


def entry(request=None, response=None, body=None) -> dict:
    code = body.get("code") if isinstance(body, dict) else None
    if not code:
        return {"messages": MESSAGES}

    key = str(code)
    if key not in MESSAGES:
        return error("unknown_code", code=key)
    return {"code": key, "message": MESSAGES[key]}
