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
    "warehouses_not_object": "'warehouses' должен быть объектом «склад: остатки».",
    "too_many_warehouses": "Слишком много складов в 'warehouses': {count} (максимум 20).",
    "invalid_warehouse_name": "Имя склада в 'warehouses' должно быть непустой строкой.",
    "reserved_warehouse_name": "Имя '{warehouse}' зарезервировано основным складом и не может быть занято.",
    "duplicate_warehouse": "Склад '{warehouse}' указан в 'warehouses' дважды.",
    "warehouse_stock_not_object": "Остатки склада '{warehouse}' должны быть объектом «код: количество».",
    "invalid_warehouse_code": "Склад '{warehouse}': код материала должен быть непустой строкой.",
    "invalid_warehouse_qty": "Склад '{warehouse}': остаток материала должен быть целым числом >= 0.",
    "missing_warehouse": "Укажите склад в поле 'warehouse'.",
    "missing_warehouse_name": "Укажите новое имя склада в поле 'new_name'.",
    "unknown_warehouse": "Склад '{warehouse}' не найден в наборе данных.",
    "warehouse_exists": "Склад '{warehouse}' уже существует.",
    "invalid_warehouse_entry": "Склад '{warehouse}': ожидается остаток «код: количество» либо объект с полями 'stock' и 'priority'.",
    "invalid_warehouse_priority": "Склад '{warehouse}': приоритет должен быть целым числом >= 1 (1 — доставить проще всего).",
    "invalid_warehouse_enabled": "Склад '{warehouse}': поле 'enabled' должно быть булевым значением.",
    "unknown_warehouse_resource": "Ресурс '{code}' не найден на складе '{warehouse}'.",
    "no_dataset": "Набор данных не загружен. Сначала загрузите набор через POST /api/v1/upload.",
    "unknown_request": "Заявка '{request_id}' не найдена в загруженном наборе.",
    "no_reservation": "У заявки '{request_id}' нет активного резерва — отменять нечего.",
    "not_cancelled": "Заявка '{request_id}' не отменена — восстанавливать нечего.",
    "cannot_restore": "Нельзя восстановить резерв заявки '{request_id}': для неё не хватает материалов.",
    "not_pending": "Заявка '{request_id}' не ожидает материалов — повышать приоритет не нужно.",
    "boost_impossible": "Повышение приоритета заявки '{request_id}' не меняет распределение материалов.",
    "edit_invalid_priority": "Заявка '{request_id}': приоритет должен быть целым числом >= 1.",
    "edit_invalid_id": "Заявка '{request_id}': новый ID должен быть непустой строкой.",
    "edit_invalid_items": "Заявка '{request_id}': позиции должны быть объектом «код: количество».",
    "edit_invalid_item_code": "Заявка '{request_id}': код материала должен быть непустой строкой.",
    "edit_invalid_item_qty": "Заявка '{request_id}', материал '{material}': количество должно быть целым числом > 0.",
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
