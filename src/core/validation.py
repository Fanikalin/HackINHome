MAX_REQUESTS = 500
MAX_MATERIALS = 100
MAX_ITEMS_PER_REQUEST = 20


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


def as_priority(value) -> int:
    if not is_int(value) or value < 1:
        raise ValueError(value)
    return value
