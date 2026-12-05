from src.api import error
from src.core import (
    MAX_ITEMS_PER_REQUEST,
    MAX_MATERIALS,
    MAX_REQUESTS,
    as_material_code,
    as_priority,
    as_request_id,
    as_request_qty,
    as_stock_qty,
    session,
)

STOCK_FIELDS = ("stock", "free_stock")


def entry(request=None, response=None, body=None) -> dict:
    if not isinstance(body, dict) or not body:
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

    return session.load(
        {
            "stock": dict(sorted(normalized_stock.items())),
            "requests": normalized_requests,
        }
    )
