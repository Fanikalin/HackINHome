MAX_REQUESTS = 500
MAX_MATERIALS = 100
MAX_ITEMS_PER_REQUEST = 20
MAX_WAREHOUSES = 20

# основной склад: имя зарезервировано и не может быть занято другим складом
MAIN_WAREHOUSE = "MAIN"
# стоимость перевозки за единицу, если transfer_cost не задана
DEFAULT_TRANSFER_COST = 1


def is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def as_material_code(code) -> str:
    if not isinstance(code, str) or not code.strip():
        raise ValueError(code)
    return code.strip()


def as_stock_qty(qty) -> int:
    if not is_int(qty) or qty < 0:
        raise ValueError(qty)
    return qty


def as_request_qty(qty) -> int:
    if not is_int(qty) or qty <= 0:
        raise ValueError(qty)
    return qty


def as_request_id(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(value)
    return value.strip()


def as_transfer_cost(value) -> int:
    if not is_int(value) or value < 0:
        raise ValueError(value)
    return value


def as_priority(value) -> int:
    if not is_int(value) or value < 1:
        raise ValueError(value)
    return value
