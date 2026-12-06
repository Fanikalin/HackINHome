from src.api import error
from src.core import (
    MAIN_WAREHOUSE,
    MAX_ITEMS_PER_REQUEST,
    MAX_MATERIALS,
    MAX_REQUESTS,
    MAX_WAREHOUSES,
    as_material_code,
    as_priority,
    as_request_id,
    as_request_qty,
    as_stock_qty,
    as_transfer_cost,
    session,
)

STOCK_FIELDS = ("stock", "free_stock")


def as_warehouse_stock(stock) -> tuple[dict | None, str | None]:
    """Нормализует сток склада; второе значение — код ошибки или None."""
    if not isinstance(stock, dict):
        return None, "warehouse_stock_not_object"
    normalized = {}
    for code, qty in stock.items():
        try:
            material = as_material_code(code)
        except ValueError:
            return None, "invalid_warehouse_code"
        try:
            quantity = as_stock_qty(qty)
        except ValueError:
            return None, "invalid_warehouse_qty"
        normalized[material] = quantity
    return normalized, None


def as_warehouse_entry(entry) -> tuple[dict | None, int, str | None]:
    """Разбирает запись склада: остатки, приоритет, код ошибки.

    Две формы: «склад: {"CORD": 2}» (приоритет 1) и
    «склад: {"stock": {...}, "priority": 2}».
    """
    if not isinstance(entry, dict):
        return None, 1, "warehouse_stock_not_object"
    if "stock" in entry:
        if not isinstance(entry["stock"], dict):
            return None, 1, "warehouse_stock_not_object"
        unknown = set(entry) - {"stock", "priority"}
        if unknown:
            return None, 1, "invalid_warehouse_entry"
        priority = entry.get("priority", 1)
        try:
            priority = as_priority(priority)
        except ValueError:
            return None, 1, "invalid_warehouse_priority"
        items, failure_code = as_warehouse_stock(entry["stock"])
        if items is None:
            return None, priority, failure_code
        return items, priority, None
    if "priority" in entry:
        # {"priority": 2} без "stock" — вероятно, опечатка в форме записи
        return None, 1, "invalid_warehouse_entry"
    items, failure_code = as_warehouse_stock(entry)
    if items is None:
        return None, 1, failure_code
    return items, 1, None


def normalize_warehouses(body, material_codes: set):
    """Необязательное поле warehouses: {"A": {"CORD": 2}, "B": {"ONT": 3}}.

    Каждая запись — остатки «код: количество» или объект с полями "stock"
    и "priority" (насколько просто доставить ресурс, 1 — проще всего).
    Возвращает (склады, текст ошибки) — ошибка None, если всё в порядке.
    Имена складов сортируются, коды внутри — тоже: детерминизм ответов.
    """
    raw = body.get("warehouses")
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        return None, error("warehouses_not_object")
    if len(raw) > MAX_WAREHOUSES:
        return None, error("too_many_warehouses", count=len(raw))

    normalized = {}
    for name, entry in raw.items():
        try:
            warehouse = as_material_code(name)
        except ValueError:
            return None, error("invalid_warehouse_name")
        if warehouse == MAIN_WAREHOUSE:
            return None, error("reserved_warehouse_name", warehouse=warehouse)
        if warehouse in normalized:
            return None, error("duplicate_warehouse", warehouse=warehouse)
        items, priority, failure_code = as_warehouse_entry(entry)
        if failure_code is not None:
            return None, error(failure_code, warehouse=warehouse)
        normalized[warehouse] = {"priority": priority, "stock": items}
        material_codes.update(items)

    return dict(sorted(normalized.items())), None


def normalize_transfer_cost(body, warehouses: dict):
    """Необязательное поле transfer_cost: за единицу или матрица склад-склад.

    Плоский вариант: {"A": 2}. Матрица: {"A": {"MAIN": 2, "B": 3}} —
    ключ MAIN означает перевозку на основной склад. Возвращает
    (стоимости, текст ошибки).
    """
    raw = body.get("transfer_cost")
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        return None, error("transfer_cost_not_object")

    normalized = {}
    for name, value in raw.items():
        try:
            source = as_material_code(name)
        except ValueError:
            return None, error("invalid_transfer_cost", warehouse=name)
        if source not in warehouses:
            return None, error(
                "unknown_warehouse_in_cost", warehouse=source
            )
        if isinstance(value, dict):
            row = {}
            for target, cost in value.items():
                try:
                    target_name = as_material_code(target)
                except ValueError:
                    return None, error("invalid_transfer_cost", warehouse=source)
                if (
                    target_name != MAIN_WAREHOUSE
                    and target_name not in warehouses
                ):
                    return None, error(
                        "unknown_warehouse_in_cost",
                        warehouse=source,
                        target=target_name,
                    )
                try:
                    row[target_name] = as_transfer_cost(cost)
                except ValueError:
                    return None, error(
                        "invalid_transfer_cost",
                        warehouse=source,
                        target=target_name,
                    )
            normalized[source] = dict(sorted(row.items()))
        else:
            try:
                normalized[source] = as_transfer_cost(value)
            except ValueError:
                return None, error("invalid_transfer_cost", warehouse=source)

    return dict(sorted(normalized.items())), None


def entry(request=None, response=None, body=None) -> dict:
    if not isinstance(body, dict):
        return error("no_data" if body is None else "not_an_object")
    if not body:
        return error("no_data")

    stock_fields = [name for name in STOCK_FIELDS if name in body]
    if not stock_fields:
        return error("missing_key", key="stock или free_stock")
    if "requests" not in body:
        return error("missing_key", key="requests")

    requests = body["requests"]

    for name in stock_fields:
        stock = body[name]
        if not isinstance(stock, dict):
            return error(
                "free_stock_not_object"
                if name == "free_stock"
                else "stock_not_object"
            )
        if len(stock) > MAX_MATERIALS:
            return error("too_many_stock", count=len(stock))
    if not isinstance(requests, list):
        return error("requests_not_list")
    if len(requests) > MAX_REQUESTS:
        return error("too_many_requests", count=len(requests))

    material_codes = set()
    normalized_stock = {}
    # Остатки можно задать полем 'stock', 'free_stock' или обоими сразу.
    # Одинаковые материалы из разных полей суммируются.
    for name in stock_fields:
        for code, qty in body[name].items():
            try:
                material = as_material_code(code)
            except ValueError:
                return error("invalid_stock_code")
            try:
                quantity = as_stock_qty(qty)
            except ValueError:
                return error("invalid_stock_qty", material=code)
            normalized_stock[material] = (
                normalized_stock.get(material, 0) + quantity
            )
            material_codes.add(material)

    if len(normalized_stock) > MAX_MATERIALS:
        return error("too_many_stock", count=len(normalized_stock))

    normalized_requests = []
    seen_ids = set()
    for index, request in enumerate(requests):
        if not isinstance(request, dict):
            return error("request_not_object", index=index)

        try:
            request_id = as_request_id(request.get("id"))
        except ValueError:
            return error("invalid_request_id", index=index)
        if request_id in seen_ids:
            return error("duplicate_request_id", request_id=request_id)
        seen_ids.add(request_id)

        try:
            priority = as_priority(request.get("priority"))
        except ValueError:
            return error("invalid_priority", request_id=request_id)

        items = request.get("items")
        if not isinstance(items, dict):
            return error("items_not_object", request_id=request_id)
        if len(items) > MAX_ITEMS_PER_REQUEST:
            return error("too_many_items", request_id=request_id, count=len(items))

        normalized_items = {}
        for code, qty in items.items():
            try:
                material = as_material_code(code)
            except ValueError:
                return error("invalid_item_code", request_id=request_id)
            try:
                quantity = as_request_qty(qty)
            except ValueError:
                return error("invalid_item_qty", request_id=request_id, material=code)
            normalized_items[material] = quantity
            material_codes.add(material)

        normalized_requests.append(
            {
                "id": request_id,
                "priority": priority,
                "items": dict(sorted(normalized_items.items())),
            }
        )

    if len(material_codes) > MAX_MATERIALS:
        return error("too_many_materials", count=len(material_codes))

    warehouses, failure = normalize_warehouses(body, material_codes)
    if failure is not None:
        return failure
    if len(material_codes) > MAX_MATERIALS:
        return error("too_many_materials", count=len(material_codes))

    # матрица перевозок и стоимости проверяются против нормализованных складов
    transfer_cost, failure = normalize_transfer_cost(body, warehouses)
    if failure is not None:
        return failure

    dataset = {
        "stock": dict(normalized_stock),
        "requests": normalized_requests,
    }
    if warehouses:
        dataset["warehouses"] = warehouses
    if transfer_cost:
        dataset["transfer_cost"] = transfer_cost

    return session.load(dataset)
