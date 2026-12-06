from src.api import error
from src.core import (
    MAX_ITEMS_PER_REQUEST,
    BoostImpossible,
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
    return {"request_id": str(request_id), "displace": plan}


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


def boost(request_id) -> dict:
    if not request_id:
        return error("missing_request_id")
    if not session.has_dataset():
        return error("no_dataset")
    try:
        return session.boost_priority(str(request_id))
    except KeyError as exc:
        return error("unknown_request", request_id=exc.args[0])
    except ValueError as exc:
        return error("not_pending", request_id=exc.args[0])
    except BoostImpossible as exc:
        return error("boost_impossible", request_id=exc.request_id)


def delete_request(request_id) -> dict:
    if not request_id:
        return error("missing_request_id")
    if not session.has_dataset():
        return error("no_dataset")
    try:
        return session.delete_request(str(request_id))
    except KeyError as exc:
        return error("unknown_request", request_id=exc.args[0])


def delete_stock(code) -> dict:
    if not isinstance(code, str) or not code.strip():
        return error("missing_code")
    if not session.has_dataset():
        return error("no_dataset")
    try:
        return session.delete_stock(code.strip())
    except KeyError:
        return error("unknown_resource", code=code.strip())


def edit_request(body) -> dict:
    if not isinstance(body, dict):
        return error("no_data")
    request_id = body.get("request_id")
    if not request_id:
        return error("missing_request_id")
    request_id = str(request_id)

    priority = None
    if "priority" in body:
        try:
            priority = as_priority(body.get("priority"))
        except ValueError:
            return error("edit_invalid_priority", request_id=request_id)

    new_id = None
    if "new_id" in body:
        try:
            new_id = as_request_id(body.get("new_id"))
        except ValueError:
            return error("edit_invalid_id", request_id=request_id)
        if new_id == request_id:
            new_id = None

    items = None
    if "items" in body:
        raw = body.get("items")
        if not isinstance(raw, dict):
            return error("edit_invalid_items", request_id=request_id)
        if len(raw) > MAX_ITEMS_PER_REQUEST:
            return error("too_many_items", request_id=request_id, count=len(raw))
        items = {}
        for code, qty in raw.items():
            try:
                material = as_material_code(code)
            except ValueError:
                return error("edit_invalid_item_code", request_id=request_id)
            try:
                quantity = as_request_qty(qty)
            except ValueError:
                return error(
                    "edit_invalid_item_qty", request_id=request_id, material=code
                )
            items[material] = quantity

    if priority is None and items is None and new_id is None:
        return error("no_data")

    try:
        return session.edit_request(request_id, priority, items, new_id)
    except KeyError as exc:
        return error("unknown_request", request_id=exc.args[0])
    except ValueError as exc:
        return error("request_exists", request_id=exc.args[0])
    except LimitExceeded as exc:
        return error(exc.code, **exc.params)


def add_warehouse(body) -> dict:
    warehouse = body.get("warehouse")
    if not isinstance(warehouse, str) or not warehouse.strip():
        return error("missing_warehouse")
    warehouse = warehouse.strip()
    try:
        return session.add_warehouse(warehouse)
    except KeyError:
        return error("warehouse_exists", warehouse=warehouse)
    except ValueError as exc:
        return error("reserved_warehouse_name", warehouse=exc.args[0])
    except LimitExceeded as exc:
        return error(exc.code, **exc.params)


def add_warehouse_stock(body) -> dict:
    warehouse = body.get("warehouse")
    if not isinstance(warehouse, str) or not warehouse.strip():
        return error("missing_warehouse")
    warehouse = warehouse.strip()
    code = body.get("code")
    if not isinstance(code, str) or not code.strip():
        return error("missing_code")
    try:
        qty = as_stock_qty(body.get("qty"))
    except ValueError:
        return error("missing_qty")
    try:
        return session.add_warehouse_stock(warehouse, code.strip(), qty)
    except KeyError:
        return error("unknown_warehouse", warehouse=warehouse)
    except ValueError:
        return error("invalid_stock_code")
    except LimitExceeded as exc:
        return error(exc.code, **exc.params)


def set_warehouse_stock(body) -> dict:
    warehouse = body.get("warehouse")
    if not isinstance(warehouse, str) or not warehouse.strip():
        return error("missing_warehouse")
    warehouse = warehouse.strip()
    code = body.get("code")
    if not isinstance(code, str) or not code.strip():
        return error("missing_code")
    code = code.strip()
    try:
        qty = as_stock_qty(body.get("qty"))
    except ValueError:
        return error("missing_qty")
    new_code = body.get("new_code")
    if new_code is not None:
        if not isinstance(new_code, str) or not new_code.strip():
            return error("missing_code")
        new_code = new_code.strip()
        if new_code == code:
            new_code = None
    try:
        return session.set_warehouse_stock(warehouse, code, qty, new_code)
    except KeyError as exc:
        if exc.args and exc.args[0] == warehouse:
            return error("unknown_warehouse", warehouse=warehouse)
        return error("unknown_warehouse_resource", warehouse=warehouse, code=code)
    except LookupError:
        return error("unknown_warehouse_resource", warehouse=warehouse, code=code)
    except ValueError as exc:
        return error("resource_code_taken", code=exc.args[0] if exc.args else None)


def set_warehouse(body) -> dict:
    warehouse = body.get("warehouse")
    if not isinstance(warehouse, str) or not warehouse.strip():
        return error("missing_warehouse")
    warehouse = warehouse.strip()

    priority = None
    if "priority" in body:
        try:
            priority = as_priority(body.get("priority"))
        except ValueError:
            return error("invalid_warehouse_priority", warehouse=warehouse)

    enabled = None
    if "enabled" in body:
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            return error("invalid_warehouse_enabled", warehouse=warehouse)

    try:
        return session.set_warehouse(warehouse, priority, enabled)
    except KeyError:
        return error("unknown_warehouse", warehouse=warehouse)


def delete_warehouse(body) -> dict:
    warehouse = body.get("warehouse")
    if not isinstance(warehouse, str) or not warehouse.strip():
        return error("missing_warehouse")
    warehouse = warehouse.strip()
    try:
        return session.delete_warehouse(warehouse)
    except KeyError:
        return error("unknown_warehouse", warehouse=warehouse)


def rename_warehouse(body) -> dict:
    warehouse = body.get("warehouse")
    if not isinstance(warehouse, str) or not warehouse.strip():
        return error("missing_warehouse")
    warehouse = warehouse.strip()
    new_name = body.get("new_name")
    if not isinstance(new_name, str) or not new_name.strip():
        return error("missing_warehouse_name")
    new_name = new_name.strip()
    try:
        return session.rename_warehouse(warehouse, new_name)
    except KeyError as exc:
        if exc.args and exc.args[0] == new_name:
            return error("warehouse_exists", warehouse=new_name)
        return error("unknown_warehouse", warehouse=warehouse)
    except ValueError as exc:
        return error(
            "reserved_warehouse_name",
            warehouse=exc.args[0] if exc.args else new_name,
        )
    except LookupError:
        return error("warehouse_exists", warehouse=new_name)


def set_warehouse_mode(body) -> dict:
    """Тумблер «С других складов»: пересчёт по основному складу или со всеми."""
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        return error("invalid_warehouse_mode")
    try:
        return session.set_warehouse_mode(enabled)
    except ValueError:
        return error("no_dataset")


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
    if action == "boost_priority":
        return boost(body.get("request_id"))
    if action == "edit_request":
        return edit_request(body)
    if action == "delete_request":
        return delete_request(body.get("request_id"))
    if action == "delete_stock":
        return delete_stock(body.get("code"))
    if action == "add_warehouse":
        return add_warehouse(body)
    if action == "add_warehouse_stock":
        return add_warehouse_stock(body)
    if action == "set_warehouse_stock":
        return set_warehouse_stock(body)
    if action == "set_warehouse":
        return set_warehouse(body)
    if action == "delete_warehouse":
        return delete_warehouse(body)
    if action == "rename_warehouse":
        return rename_warehouse(body)
    if action == "set_warehouse_mode":
        return set_warehouse_mode(body)
    return error("invalid_action", action=str(action))
