from src.api import error
from src.core import (
    MAX_ITEMS_PER_REQUEST,
    LimitExceeded,
    RestoreImpossible,
    as_material_code,
    as_priority,
    as_request_id,
    as_request_qty,
    as_stock_qty,
    session,
)


def add_request(payload) -> dict:
    if not isinstance(payload, dict):
        return error("missing_request")

    try:
        request_id = as_request_id(payload.get("id"))
    except ValueError:
        return error("new_invalid_id")

    try:
        priority = as_priority(payload.get("priority"))
    except ValueError:
        return error("new_invalid_priority")

    items = payload.get("items")
    if not isinstance(items, dict):
        return error("new_invalid_items")
    if len(items) > MAX_ITEMS_PER_REQUEST:
        return error("too_many_items", request_id=request_id, count=len(items))

    normalized_items = {}
    for code, qty in items.items():
        try:
            material = as_material_code(code)
        except ValueError:
            return error("new_invalid_item_code")
        try:
            quantity = as_request_qty(qty)
        except ValueError:
            return error("new_invalid_item_qty", material=code)
        normalized_items[material] = quantity

    request = {
        "id": request_id,
        "priority": priority,
        "items": dict(sorted(normalized_items.items())),
    }

    try:
        return session.add_request(request)
    except KeyError:
        return error("request_exists", request_id=request_id)
    except LimitExceeded as exc:
        return error(exc.code, **exc.params)


def add_stock(code, qty) -> dict:
    if not isinstance(code, str) or not code.strip():
        return error("missing_code")
    try:
        material = as_material_code(code)
    except ValueError:
        return error("invalid_stock_code")
    try:
        quantity = as_stock_qty(qty)
    except ValueError:
        return error("missing_qty")

    try:
        return session.add_stock(material, quantity)
    except LimitExceeded as exc:
        return error(exc.code, **exc.params)


def set_stock(body) -> dict:
    code = body.get("code")
    qty = body.get("qty")
    new_code = body.get("new_code")

    if not isinstance(code, str) or not code.strip():
        return error("missing_code")
    try:
        qty = as_stock_qty(qty)
    except ValueError:
        return error("missing_qty")
    if new_code is not None:
        if not isinstance(new_code, str) or not new_code.strip():
            return error("missing_code")
        new_code = new_code.strip()
        if new_code == code.strip():
            new_code = None

    try:
        return session.set_stock(code.strip(), qty, new_code)
    except KeyError:
        return error("unknown_resource", code=code.strip())
    except ValueError:
        return error("resource_code_taken", code=new_code)


def cancel(request_id) -> dict:
    if not request_id:
        return error("missing_request_id")
    if not session.has_dataset():
        return error("no_dataset")
    try:
        return session.cancel(str(request_id))
    except KeyError as exc:
        return error("unknown_request", request_id=exc.args[0])
    except ValueError as exc:
        return error("no_reservation", request_id=exc.args[0])


def restore_plan(request_id) -> dict:
    if not request_id:
        return error("missing_request_id")
    if not session.has_dataset():
        return error("no_dataset")
    try:
        plan = session.restore_plan(str(request_id))
    except KeyError as exc:
        return error("unknown_request", request_id=exc.args[0])
    except ValueError as exc:
        return error("not_cancelled", request_id=exc.args[0])
    except RestoreImpossible as exc:
        return error("cannot_restore", request_id=exc.request_id)
    return {"request_id": str(request_id), "cancel": plan}


def restore(request_id) -> dict:
    if not request_id:
        return error("missing_request_id")
    if not session.has_dataset():
        return error("no_dataset")
    try:
        return session.restore(str(request_id))
    except KeyError as exc:
        return error("unknown_request", request_id=exc.args[0])
    except ValueError as exc:
        return error("not_cancelled", request_id=exc.args[0])
    except RestoreImpossible as exc:
        return error("cannot_restore", request_id=exc.request_id)


def entry(request=None, response=None, body=None) -> dict:
    if not isinstance(body, dict) or not body:
        return error("no_data")

    action = body.get("action")

    if action is None:
        return cancel(body.get("request_id"))
    if action == "cancel":
        return cancel(body.get("request_id"))
    if action == "restore_plan":
        return restore_plan(body.get("request_id"))
    if action == "restore":
        return restore(body.get("request_id"))
    if action == "add_request":
        return add_request(body.get("request"))
    if action == "add_stock":
        return add_stock(body.get("code"), body.get("qty"))
    if action == "set_stock":
        return set_stock(body)
    return error("invalid_action", action=str(action))
