"""Межскладской режим: warehouses, transfer_cost, план перемещений.

Ключевые гарантии:
- без warehouses (или с пустым словарём) поведение и экспорт байт-в-байт
  совпадают с текущим MVP;
- дефицит заявки добирается с других складов по минимальной стоимости
  перевозки (при равной стоимости — по имени склада);
- заявка либо покрывается полностью, либо остаётся pending с дефицитом;
- закон сохранения: сток каждого склада = свободно + выданные резервы;
- детерминизм и неизменный обязательный формат выгрузки.
"""

import importlib
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import src  # noqa: E402

session_module = importlib.import_module("src.core.session")
SETS = ROOT / "tests" / "sets"
EXPECTED = ROOT / "tests" / "expected"

OLD_SETS = [
    "demo",
    "priority",
    "deficit",
    "zero_stock",
    "single",
    "empty",
    "boundary",
    "big",
]


def load_set(name: str) -> dict:
    return json.loads((SETS / f"{name}.json").read_text(encoding="utf-8"))


def post(client: TestClient, path: str, payload: dict, session_id: str):
    return client.post(path, json=payload, headers={"X-Session-Id": session_id})


@pytest.fixture()
def client(tmp_path, monkeypatch):
    # Не трогаем рабочий data/sessions.json во время тестов.
    monkeypatch.setattr(session_module.store, "_path", str(tmp_path / "sessions.json"))
    session_module.store._sessions.clear()
    with TestClient(src.app) as test_client:
        yield test_client


def upload(client, dataset, sid):
    response = post(client, "/api/v1/upload", dataset, sid)
    assert response.status_code == 200
    assert "error" not in response.json(), response.json()
    return response.json()


def assert_conservation(view: dict) -> None:
    """Сток каждого склада = свободно + выданные резервы (по источникам)."""
    from_main: dict[str, int] = {}
    from_warehouse: dict[str, dict[str, int]] = {}
    for request in view["requests"]:
        for code, by_location in (request.get("sources") or {}).items():
            for location, qty in by_location.items():
                if location == "MAIN":
                    from_main[code] = from_main.get(code, 0) + qty
                else:
                    pool = from_warehouse.setdefault(location, {})
                    pool[code] = pool.get(code, 0) + qty

    stock = view["stock"]
    for code, qty in stock.items():
        assert view["free_stock"].get(code, 0) + from_main.get(code, 0) == qty
    for name, entry in (view.get("warehouses") or {}).items():
        wh_stock = entry["stock"] if isinstance(entry, dict) else entry
        free = view["warehouse_free"].get(name, {})
        taken = from_warehouse.get(name, {})
        for code, qty in wh_stock.items():
            assert free.get(code, 0) + taken.get(code, 0) == qty, (
                f"склад {name}, материал {code}"
            )


# ---------------------------------------------------------------------------
# Обратная совместимость: отсутствие warehouses ничего не меняет
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", OLD_SETS)
def test_missing_or_empty_warehouses_keeps_result(client, name):
    dataset = load_set(name)
    plain = upload(client, dataset, f"wh-plain-{name}")
    export_plain = post(client, "/api/v1/export", {}, f"wh-plain-{name}")

    with_empty = dict(dataset)
    with_empty["warehouses"] = {}
    with_empty["transfer_cost"] = {}
    upload(client, with_empty, f"wh-empty-{name}")
    export_empty = post(client, "/api/v1/export", {}, f"wh-empty-{name}")

    # выгрузка байт-в-байт одинакова
    assert export_plain.text == export_empty.text
    # во view нет складских полей: ровно как сейчас плюс состояние тумблера
    assert set(plain) == {
        "stock",
        "requests",
        "free_stock",
        "summary",
        "warehouse_mode",
    }
    assert plain["warehouse_mode"] is False
    assert all("sources" not in request for request in plain["requests"])


def test_demo_export_byte_identical_without_warehouses(client):
    dataset = load_set("demo")
    upload(client, dataset, "wh-demo-etalon")
    response = post(client, "/api/v1/export", {}, "wh-demo-etalon")
    downloaded = json.dumps(response.json(), ensure_ascii=False, indent=2)
    reference = (EXPECTED / "expected_before_cancel.json").read_text(
        encoding="utf-8"
    )
    assert downloaded == reference.rstrip("\n")


def test_export_format_unchanged_for_warehouse_dataset(client):
    dataset = {
        "stock": {"CORD": 1},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 2}}],
        "warehouses": {"A": {"CORD": 1}},
    }
    upload(client, dataset, "wh-export-format")
    export = post(client, "/api/v1/export", {}, "wh-export-format").json()
    # обязательные поля выгрузки не меняются
    assert set(export) == {"requests", "free_stock"}
    assert all(
        set(request) == {"id", "status", "shortages"}
        for request in export["requests"]
    )
    assert list(export["free_stock"]) == ["CORD"]


# ---------------------------------------------------------------------------
# Добор со второго склада, план перемещений, стоимость
# ---------------------------------------------------------------------------


def test_cover_deficit_from_warehouses(client):
    dataset = {
        "stock": {"CORD": 2},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 5}}],
        "warehouses": {"A": {"CORD": 2}, "B": {"CORD": 4}},
        "transfer_cost": {"A": 1, "B": 2},
    }
    view = upload(client, dataset, "wh-cover")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "reserved"
    assert by_id["R1"]["reserved"] == {"CORD": 5}
    # сначала основной склад, затем дешёвый A, остаток — B
    assert by_id["R1"]["sources"] == {"CORD": {"MAIN": 2, "A": 2, "B": 1}}
    assert by_id["R1"]["deficit"] == {}

    assert view["free_stock"] == {"CORD": 0}
    assert view["warehouse_free"] == {"A": {"CORD": 0}, "B": {"CORD": 3}}
    assert view["warehouses"] == {
        "A": {"stock": {"CORD": 2}, "priority": 1, "enabled": True},
        "B": {"stock": {"CORD": 4}, "priority": 1, "enabled": True},
    }
    assert view["stock_totals"] == {"CORD": 8}
    assert view["transfer_costs"] == {"A": 1, "B": 2}
    assert view["transfers"] == [
        {"from": "A", "to": "MAIN", "items": {"CORD": 2}, "cost": 2},
        {"from": "B", "to": "MAIN", "items": {"CORD": 1}, "cost": 2},
    ]
    assert view["transfer_cost_total"] == 4
    assert_conservation(view)


def test_warehouses_set_scenario(client):
    """Сценарий набора tests/sets/warehouses.json — все ветки режима.

    R601 — хватает основного склада; R602 — добор с более дешёвого BETA;
    R603 — BETA дешевле ALPHA, несмотря на алфавитный порядок имён;
    R604 — материал есть только на другом складе; R605 — не хватает даже
    с учётом всех складов: pending с дефицитом, материалы не распыляются.
    """
    dataset = load_set("warehouses")
    view = upload(client, dataset, "wh-set")
    by_id = {request["id"]: request for request in view["requests"]}
    assert {rid: r["status"] for rid, r in by_id.items()} == {
        "R601": "reserved",
        "R602": "reserved",
        "R603": "reserved",
        "R604": "reserved",
        "R605": "pending",
    }
    assert by_id["R601"]["sources"] == {
        "CORD": {"MAIN": 3},
        "ONT": {"MAIN": 1},
    }
    assert by_id["R602"]["sources"] == {
        "CORD": {"MAIN": 1, "BETA": 2},
        "ONT": {"MAIN": 1, "BETA": 1},
    }
    assert by_id["R603"]["sources"] == {
        "CORD": {"BETA": 1},
        "ONT": {"BETA": 1},
    }
    assert by_id["R604"]["sources"] == {"BOLT": {"ALPHA": 2}}
    assert by_id["R605"]["reserved"] == {}
    assert by_id["R605"]["deficit"] == {"CORD": 1, "ONT": 1}

    assert view["free_stock"] == {"CORD": 0, "ONT": 0, "BOLT": 0}
    assert view["warehouse_free"] == {
        "ALPHA": {"CORD": 2, "ONT": 1, "BOLT": 1},
        "BETA": {"CORD": 0, "ONT": 2},
    }
    assert view["stock_totals"] == {"CORD": 9, "ONT": 7, "BOLT": 3}
    assert view["transfers"] == [
        {"from": "ALPHA", "to": "MAIN", "items": {"BOLT": 2}, "cost": 6},
        {"from": "BETA", "to": "MAIN", "items": {"CORD": 3, "ONT": 2}, "cost": 5},
    ]
    assert view["transfer_cost_total"] == 11
    assert_conservation(view)

    export = post(client, "/api/v1/export", {}, "wh-set")
    assert export.json() == {
        "requests": [
            {"id": "R601", "status": "reserved", "shortages": {}},
            {"id": "R602", "status": "reserved", "shortages": {}},
            {"id": "R603", "status": "reserved", "shortages": {}},
            {"id": "R604", "status": "reserved", "shortages": {}},
            {
                "id": "R605",
                "status": "waiting",
                "shortages": {"CORD": 1, "ONT": 1},
            },
        ],
        "free_stock": {"CORD": 0, "ONT": 0, "BOLT": 0},
    }

    # детерминизм: тот же набор в другой сессии — тот же ответ
    second = upload(client, dataset, "wh-set-b")
    assert second == view
    assert post(client, "/api/v1/export", {}, "wh-set-b").text == export.text


def test_transfers_aggregate_across_requests(client):
    dataset = {
        "stock": {"CORD": 1},
        "requests": [
            {"id": "R1", "priority": 1, "items": {"CORD": 2}},
            {"id": "R2", "priority": 2, "items": {"CORD": 2}},
        ],
        "warehouses": {"A": {"CORD": 5}},
    }
    view = upload(client, dataset, "wh-aggregate")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["sources"] == {"CORD": {"MAIN": 1, "A": 1}}
    assert by_id["R2"]["sources"] == {"CORD": {"A": 2}}
    # перемещения обоих заявок сходятся в один план по складу A
    assert view["transfers"] == [
        {"from": "A", "to": "MAIN", "items": {"CORD": 3}, "cost": 3},
    ]
    assert view["transfer_cost_total"] == 3
    assert_conservation(view)


# ---------------------------------------------------------------------------
# Выбор склада: минимальная стоимость, дефолт, матрица
# ---------------------------------------------------------------------------


def test_cheaper_warehouse_is_chosen(client):
    dataset = {
        "stock": {"CORD": 0},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 2}}],
        "warehouses": {"EXPENSIVE": {"CORD": 5}, "CHEAP": {"CORD": 5}},
        "transfer_cost": {"EXPENSIVE": 5, "CHEAP": 1},
    }
    view = upload(client, dataset, "wh-cheap")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["sources"] == {"CORD": {"CHEAP": 2}}
    assert view["transfers"] == [
        {"from": "CHEAP", "to": "MAIN", "items": {"CORD": 2}, "cost": 2},
    ]
    assert view["warehouse_free"] == {
        "CHEAP": {"CORD": 3},
        "EXPENSIVE": {"CORD": 5},
    }


def test_transfer_cost_matrix_uses_main_target(client):
    dataset = {
        "stock": {"CORD": 0},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 2}}],
        "warehouses": {"EXPENSIVE": {"CORD": 5}, "CHEAP": {"CORD": 5}},
        # матрица склад-склад: перевозки на основной склад — ключ MAIN
        "transfer_cost": {
            "EXPENSIVE": {"MAIN": 5, "CHEAP": 1},
            "CHEAP": {"MAIN": 1, "EXPENSIVE": 9},
        },
    }
    view = upload(client, dataset, "wh-matrix")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["sources"] == {"CORD": {"CHEAP": 2}}
    assert view["transfers"] == [
        {"from": "CHEAP", "to": "MAIN", "items": {"CORD": 2}, "cost": 2},
    ]


def test_default_cost_without_transfer_cost(client):
    # стоимости не заданы: дефолт 1 у всех, при равенстве решает имя склада
    dataset = {
        "stock": {"CORD": 0},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 1}}],
        "warehouses": {"B": {"CORD": 3}, "A": {"CORD": 3}},
    }
    view = upload(client, dataset, "wh-default-cost")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "reserved"
    assert by_id["R1"]["sources"] == {"CORD": {"A": 1}}
    assert view["transfer_costs"] == {"A": 1, "B": 1}
    assert view["transfer_cost_total"] == 1


def test_cheaper_warehouse_wins_even_with_later_name(client):
    # минимум стоимости важнее алфавитного порядка имён
    dataset = {
        "stock": {"CORD": 0},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 1}}],
        "warehouses": {"AAA": {"CORD": 3}, "ZZZ": {"CORD": 3}},
        "transfer_cost": {"AAA": 4, "ZZZ": 2},
    }
    view = upload(client, dataset, "wh-cost-over-name")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["sources"] == {"CORD": {"ZZZ": 1}}


# ---------------------------------------------------------------------------
# Дефицит: не хватает даже с учётом всех складов — заявка остаётся pending
# ---------------------------------------------------------------------------


def test_pending_with_deficit_when_everywhere_short(client):
    dataset = {
        "stock": {"CORD": 1},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 10}}],
        "warehouses": {"A": {"CORD": 2}, "B": {"CORD": 3}},
    }
    view = upload(client, dataset, "wh-deficit")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "pending"
    # частичный резерв запрещён: материалы не распыляются
    assert by_id["R1"]["reserved"] == {}
    assert by_id["R1"]["sources"] == {}
    # дефицит считается с учётом свободных остатков всех складов: 10 - 1 - 2 - 3
    assert by_id["R1"]["deficit"] == {"CORD": 4}
    assert view["free_stock"] == {"CORD": 1}
    assert view["warehouse_free"] == {"A": {"CORD": 2}, "B": {"CORD": 3}}
    assert view["transfers"] == []
    assert_conservation(view)

    export = post(client, "/api/v1/export", {}, "wh-deficit").json()
    assert export == {
        "requests": [
            {"id": "R1", "status": "waiting", "shortages": {"CORD": 4}}
        ],
        "free_stock": {"CORD": 1},
    }


def test_partial_warehouse_availability_is_not_reserved(client):
    # на складах есть лишь часть — резерв не выдаётся, основной склад не тратится
    dataset = {
        "stock": {"CORD": 3},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 5}}],
        "warehouses": {"A": {"CORD": 1}},
    }
    view = upload(client, dataset, "wh-partial")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "pending"
    assert view["free_stock"] == {"CORD": 3}
    assert view["warehouse_free"] == {"A": {"CORD": 1}}
    assert view["transfers"] == []


# ---------------------------------------------------------------------------
# Отмена, приоритеты и перезагрузка в межскладском режиме
# ---------------------------------------------------------------------------


def test_cancel_returns_materials_to_source_warehouse(client):
    dataset = {
        "stock": {"CORD": 0},
        "requests": [
            {"id": "R1", "priority": 1, "items": {"CORD": 2}},
            {"id": "R2", "priority": 2, "items": {"CORD": 2}},
        ],
        "warehouses": {"A": {"CORD": 3}},
    }
    view = upload(client, dataset, "wh-cancel")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["sources"] == {"CORD": {"A": 2}}
    # A остался 1 — R2 ждёт
    assert by_id["R2"]["status"] == "pending"

    response = post(client, "/api/v1/edit", {"request_id": "R1"}, "wh-cancel")
    assert response.status_code == 200
    view = response.json()
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "cancelled"
    # освободившееся вернулось на склад A и перешло ожидающей R2
    assert by_id["R2"]["status"] == "reserved"
    assert by_id["R2"]["sources"] == {"CORD": {"A": 2}}
    assert view["warehouse_free"] == {"A": {"CORD": 1}}
    assert view["transfers"] == [
        {"from": "A", "to": "MAIN", "items": {"CORD": 2}, "cost": 2},
    ]
    assert_conservation(view)

    export = post(client, "/api/v1/export", {}, "wh-cancel").json()
    assert export == {
        "requests": [
            {"id": "R1", "status": "cancelled", "shortages": {}},
            {"id": "R2", "status": "reserved", "shortages": {}},
        ],
        "free_stock": {"CORD": 0},
    }


def test_boost_considers_warehouses(client):
    # R0 (p2) не хватает на основном, но хватает с A; R1 (p1) занимает основной
    dataset = {
        "stock": {"CORD": 2},
        "requests": [
            {"id": "R0", "priority": 2, "items": {"CORD": 3}},
            {"id": "R1", "priority": 1, "items": {"CORD": 2}},
        ],
        "warehouses": {"A": {"CORD": 2}},
    }
    view = upload(client, dataset, "wh-boost")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R0"]["status"] == "pending"
    assert by_id["R0"]["can_boost"] is True

    response = post(
        client,
        "/api/v1/edit",
        {"action": "boost_priority", "request_id": "R0"},
        "wh-boost",
    )
    assert response.status_code == 200
    view = response.json()
    by_id = {request["id"]: request for request in view["requests"]}
    # вне очереди: основной склад + добор с A
    assert by_id["R0"]["status"] == "reserved"
    assert by_id["R0"]["sources"] == {"CORD": {"MAIN": 2, "A": 1}}
    assert by_id["R1"]["status"] == "pending"
    assert by_id["R1"]["deficit"] == {"CORD": 1}
    assert_conservation(view)


def test_warehouse_session_survives_reload(client):
    dataset = {
        "stock": {"CORD": 2},
        "requests": [
            {"id": "R1", "priority": 1, "items": {"CORD": 5}},
            {"id": "R2", "priority": 2, "items": {"CORD": 1}},
        ],
        "warehouses": {"A": {"CORD": 3}, "B": {"CORD": 2}},
        "transfer_cost": {"A": 1, "B": 2},
    }
    upload(client, dataset, "wh-reload")
    response = post(client, "/api/v1/edit", {"request_id": "R2"}, "wh-reload")
    assert response.json()["cancelled"] == "R2"

    session_module.store.save()
    reloaded = session_module.SessionStore(session_module.store._path)
    restored = reloaded.get("wh-reload").view(boost_flags=True)
    original = post(client, "/api/v1/state", {}, "wh-reload").json()
    assert restored == original
    assert_conservation(restored)

    export = post(client, "/api/v1/export", {}, "wh-reload").json()
    assert reloaded.get("wh-reload").export() == export


# ---------------------------------------------------------------------------
# API state/distribute: разбивка «всего / по складам» и план перемещений
# ---------------------------------------------------------------------------


def test_state_and_distribute_expose_warehouse_breakdown(client):
    dataset = {
        "stock": {"CORD": 2},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 5}}],
        "warehouses": {"A": {"CORD": 3}},
        "transfer_cost": {"A": 2},
    }
    upload(client, dataset, "wh-api")
    for path in ("/api/v1/state", "/api/v1/distribute"):
        view = post(client, path, {}, "wh-api").json()
        assert view["warehouses"] == {
            "A": {"stock": {"CORD": 3}, "priority": 1, "enabled": True}
        }
        assert view["warehouse_free"] == {"A": {"CORD": 0}}
        assert view["stock_totals"] == {"CORD": 5}
        assert view["transfer_costs"] == {"A": 2}
        assert view["transfers"] == [
            {"from": "A", "to": "MAIN", "items": {"CORD": 3}, "cost": 6},
        ]
        assert view["transfer_cost_total"] == 6
        by_id = {request["id"]: request for request in view["requests"]}
        assert by_id["R1"]["sources"] == {"CORD": {"MAIN": 2, "A": 3}}

    detail = post(
        client, "/api/v1/distribute", {"request_id": "R1"}, "wh-api"
    ).json()
    assert detail["sources"] == {"CORD": {"MAIN": 2, "A": 3}}


# ---------------------------------------------------------------------------
# Детерминизм
# ---------------------------------------------------------------------------


def test_warehouse_distribution_is_deterministic(client):
    dataset = {
        "stock": {"CORD": 2, "ONT": 1},
        "requests": [
            {"id": "R2", "priority": 2, "items": {"CORD": 3, "ONT": 2}},
            {"id": "R1", "priority": 1, "items": {"CORD": 2}},
            {"id": "R3", "priority": 3, "items": {"CORD": 1, "ONT": 1}},
        ],
        "warehouses": {
            "B": {"CORD": 4, "ONT": 1},
            "A": {"CORD": 2, "ONT": 2},
            "C": {"CORD": 1},
        },
        "transfer_cost": {"A": 2, "B": 3, "C": 3},
    }
    first = upload(client, dataset, "wh-det-a")
    export_first = post(client, "/api/v1/export", {}, "wh-det-a")
    second = upload(client, dataset, "wh-det-b")
    export_second = post(client, "/api/v1/export", {}, "wh-det-b")

    # одинаковый вход -> одинаковый ответ state и байт-в-байт одинаковый экспорт
    assert first == second
    assert export_first.text == export_second.text
    assert_conservation(first)


# ---------------------------------------------------------------------------
# Валидация входа: ошибки указаны, предыдущий набор сохранён
# ---------------------------------------------------------------------------


def test_invalid_warehouses_reports_reason(client):
    upload(client, load_set("demo"), "wh-invalid")
    cases = [
        ("warehouses", "not-an-object", "warehouses_not_object"),
        ("warehouses", {"MAIN": {"CORD": 1}}, "reserved_warehouse_name"),
        ("warehouses", {"A": {"CORD": -1}}, "invalid_warehouse_qty"),
        ("warehouses", {"A": {"CORD": 1.5}}, "invalid_warehouse_qty"),
        ("warehouses", {"": {"CORD": 1}}, "invalid_warehouse_name"),
        ("transfer_cost", {"NOPE": 1}, "unknown_warehouse_in_cost"),
        ("transfer_cost", {"A": -1}, "invalid_transfer_cost"),
        ("transfer_cost", "fast", "transfer_cost_not_object"),
    ]
    for key, value, expected_error in cases:
        dataset = dict(load_set("demo"))
        warehouses = {"A": {"CORD": 1}} if key == "transfer_cost" else value
        if key == "transfer_cost":
            dataset["warehouses"] = warehouses
        dataset[key] = value
        response = post(client, "/api/v1/upload", dataset, "wh-invalid")
        assert response.status_code == 200
        body = response.json()
        assert body.get("error") == expected_error, (key, value, body)

    # предыдущий набор не тронут
    export = post(client, "/api/v1/export", {}, "wh-invalid").json()
    expected = json.loads(
        (EXPECTED / "expected_before_cancel.json").read_text(encoding="utf-8")
    )
    assert export == expected


def test_transfer_cost_matrix_with_unknown_target_rejected(client):
    dataset = dict(load_set("demo"))
    dataset["warehouses"] = {"A": {"CORD": 1}}
    dataset["transfer_cost"] = {"A": {"NOPE": 1}}
    response = post(client, "/api/v1/upload", dataset, "wh-matrix-bad")
    assert response.json()["error"] == "unknown_warehouse_in_cost"


def test_transfer_cost_without_warehouses_rejected(client):
    # стоимость перевозки без складов не имеет смысла
    dataset = dict(load_set("demo"))
    dataset["transfer_cost"] = {"A": 1}
    response = post(client, "/api/v1/upload", dataset, "wh-cost-alone")
    assert response.json()["error"] == "unknown_warehouse_in_cost"


# ---------------------------------------------------------------------------
# Приоритет склада: 1 — доставить проще всего, добор начинается с него
# ---------------------------------------------------------------------------


def test_warehouse_priority_orders_sourcing(client):
    # приоритет важнее стоимости: SLOW (p1, дорого) раньше FAST (p2, дёшево)
    dataset = {
        "stock": {"CORD": 0},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 2}}],
        "warehouses": {
            "FAST": {"priority": 2, "stock": {"CORD": 5}},
            "SLOW": {"priority": 1, "stock": {"CORD": 5}},
        },
        "transfer_cost": {"FAST": 1, "SLOW": 9},
    }
    view = upload(client, dataset, "wh-priority-order")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["sources"] == {"CORD": {"SLOW": 2}}
    assert {name: entry["priority"] for name, entry in view["warehouses"].items()} == {
        "FAST": 2,
        "SLOW": 1,
    }


def test_warehouse_entry_legacy_and_extended_shapes(client):
    # старая форма «склад: остатки» и новая со "stock"/"priority" эквивалентны
    dataset = {
        "stock": {"CORD": 0},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 1}}],
        "warehouses": {
            "OLD": {"CORD": 3},
            "NEW": {"stock": {"CORD": 3}, "priority": 2},
        },
    }
    view = upload(client, dataset, "wh-shapes")
    assert view["warehouses"] == {
        "NEW": {"stock": {"CORD": 3}, "priority": 2, "enabled": True},
        "OLD": {"stock": {"CORD": 3}, "priority": 1, "enabled": True},
    }
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["sources"] == {"CORD": {"OLD": 1}}

    # {"priority": 2} без "stock" — опечатка, причина указана
    bad = dict(dataset)
    bad["warehouses"] = {"NEW": {"priority": 2}}
    response = post(client, "/api/v1/upload", bad, "wh-shapes-bad")
    assert response.json()["error"] == "invalid_warehouse_entry"


def test_warehouse_priority_validation_and_edit(client):
    dataset = {
        "stock": {"CORD": 0},
        "requests": [],
        "warehouses": {"A": {"CORD": 1}},
    }
    upload(client, dataset, "wh-prio-edit")
    response = post(
        client,
        "/api/v1/edit",
        {"action": "set_warehouse", "warehouse": "A", "priority": 0},
        "wh-prio-edit",
    )
    assert response.json()["error"] == "invalid_warehouse_priority"

    response = post(
        client,
        "/api/v1/edit",
        {"action": "set_warehouse", "warehouse": "A", "priority": 3},
        "wh-prio-edit",
    )
    assert response.json()["warehouses"]["A"]["priority"] == 3
    response = post(
        client,
        "/api/v1/edit",
        {"action": "set_warehouse", "warehouse": "NOPE", "priority": 1},
        "wh-prio-edit",
    )
    assert response.json()["error"] == "unknown_warehouse"


# ---------------------------------------------------------------------------
# «Склад не работает»: сток недоступен новым резервам, выданные сохраняются
# ---------------------------------------------------------------------------


def test_disabled_warehouse_stops_sourcing(client):
    dataset = {
        "stock": {"CORD": 0},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 2}}],
        "warehouses": {"A": {"CORD": 3}},
    }
    view = upload(client, dataset, "wh-disable")
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "reserved"

    # выключаем: сток A больше не считается доступным
    response = post(
        client,
        "/api/v1/edit",
        {"action": "set_warehouse", "warehouse": "A", "enabled": False},
        "wh-disable",
    )
    assert response.status_code == 200
    view = response.json()
    assert view["warehouses"]["A"]["enabled"] is False
    # резерв R1 нельзя обеспечить с работающих складов — переходит в ожидание
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "pending"
    assert by_id["R1"]["deficit"] == {"CORD": 2}
    assert view["transfers"] == []
    assert view["warehouse_free"]["A"]["CORD"] == 3

    # новая заявка тоже не обеспечивается: дефицит с учётом того, что A не работает
    response = post(
        client,
        "/api/v1/edit",
        {"action": "add_request", "request": {"id": "R2", "priority": 2, "items": {"CORD": 1}}},
        "wh-disable",
    )
    view = response.json()
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "pending"
    assert by_id["R2"]["status"] == "pending"
    assert by_id["R2"]["deficit"] == {"CORD": 1}
    assert view["transfers"] == []
    assert_conservation(view)

    # включаем обратно: резервы возвращаются по приоритетам — R1 (p1) первой
    response = post(
        client,
        "/api/v1/edit",
        {"action": "set_warehouse", "warehouse": "A", "enabled": True},
        "wh-disable",
    )
    view = response.json()
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "reserved"
    assert by_id["R1"]["sources"] == {"CORD": {"A": 2}}
    assert by_id["R2"]["status"] == "reserved"
    assert by_id["R2"]["sources"] == {"CORD": {"A": 1}}
    assert view["warehouse_free"]["A"]["CORD"] == 0
    assert view["transfers"] == [
        {"from": "A", "to": "MAIN", "items": {"CORD": 3}, "cost": 3},
    ]
    assert_conservation(view)


def test_disabled_warehouse_not_counted_in_deficit(client):
    dataset = {
        "stock": {"CORD": 1},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 7}}],
        "warehouses": {"A": {"CORD": 2}, "B": {"CORD": 3}},
    }
    view = upload(client, dataset, "wh-disable-deficit")
    by_id = {request["id"]: request for request in view["requests"]}
    # 7 - 1 (основной) - 2 (A) - 3 (B) = 1
    assert by_id["R1"]["deficit"] == {"CORD": 1}
    response = post(
        client,
        "/api/v1/edit",
        {"action": "set_warehouse", "warehouse": "B", "enabled": False},
        "wh-disable-deficit",
    )
    view = response.json()
    by_id = {request["id"]: request for request in view["requests"]}
    # выключенный B (3) не считается: 7 - 1 - 2 = 4
    assert by_id["R1"]["deficit"] == {"CORD": 4}


# ---------------------------------------------------------------------------
# Управление ресурсами склада через /api/v1/edit
# ---------------------------------------------------------------------------


def test_warehouse_resource_crud(client):
    upload(client, {"stock": {}, "requests": []}, "wh-crud")
    # создание склада
    view = post(
        client, "/api/v1/edit", {"action": "add_warehouse", "warehouse": "Склад A"}, "wh-crud"
    ).json()
    assert view["warehouses"]["Склад A"]["stock"] == {}
    # дубликат и зарезервированное имя
    response = post(
        client, "/api/v1/edit", {"action": "add_warehouse", "warehouse": "Склад A"}, "wh-crud"
    )
    assert response.json()["error"] == "warehouse_exists"
    response = post(
        client, "/api/v1/edit", {"action": "add_warehouse", "warehouse": "MAIN"}, "wh-crud"
    )
    assert response.json()["error"] == "reserved_warehouse_name"

    # добавление ресурса
    view = post(
        client,
        "/api/v1/edit",
        {"action": "add_warehouse_stock", "warehouse": "Склад A", "code": "CORD", "qty": 2},
        "wh-crud",
    ).json()
    assert view["warehouses"]["Склад A"]["stock"] == {"CORD": 2}
    # инкремент
    view = post(
        client,
        "/api/v1/edit",
        {"action": "add_warehouse_stock", "warehouse": "Склад A", "code": "CORD", "qty": 1},
        "wh-crud",
    ).json()
    assert view["warehouses"]["Склад A"]["stock"] == {"CORD": 3}

    # правка количества
    view = post(
        client,
        "/api/v1/edit",
        {"action": "set_warehouse_stock", "warehouse": "Склад A", "code": "CORD", "qty": 5},
        "wh-crud",
    ).json()
    assert view["warehouses"]["Склад A"]["stock"] == {"CORD": 5}

    # переименование кода
    view = post(
        client,
        "/api/v1/edit",
        {"action": "set_warehouse_stock", "warehouse": "Склад A", "code": "CORD", "qty": 5, "new_code": "CABLE"},
        "wh-crud",
    ).json()
    assert view["warehouses"]["Склад A"]["stock"] == {"CABLE": 5}

    # ошибки: неизвестный склад и ресурс, неверное количество
    response = post(
        client,
        "/api/v1/edit",
        {"action": "set_warehouse_stock", "warehouse": "NOPE", "code": "CABLE", "qty": 1},
        "wh-crud",
    )
    assert response.json()["error"] == "unknown_warehouse"
    response = post(
        client,
        "/api/v1/edit",
        {"action": "set_warehouse_stock", "warehouse": "Склад A", "code": "ONT", "qty": 1},
        "wh-crud",
    )
    assert response.json()["error"] == "unknown_warehouse_resource"
    response = post(
        client,
        "/api/v1/edit",
        {"action": "add_warehouse_stock", "warehouse": "Склад A", "code": "CORD", "qty": -1},
        "wh-crud",
    )
    assert response.json()["error"] == "missing_qty"

    # ресурс склада участвует в распределении
    view = post(
        client,
        "/api/v1/edit",
        {"action": "add_request", "request": {"id": "R1", "priority": 1, "items": {"CABLE": 4}}},
        "wh-crud",
    ).json()
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "reserved"
    assert by_id["R1"]["sources"] == {"CABLE": {"Склад A": 4}}
    assert_conservation(view)


def test_warehouse_state_survives_reload_with_priority(client):
    dataset = {
        "stock": {"CORD": 0},
        "requests": [{"id": "R1", "priority": 1, "items": {"CORD": 2}}],
        "warehouses": {"A": {"stock": {"CORD": 4}, "priority": 2}},
    }
    upload(client, dataset, "wh-reload2")
    # R1 зарезервирована со склада A, затем склад выключают: источник
    # недоступен — резерв уходит в ожидание и остаётся там после рестарта
    response = post(
        client,
        "/api/v1/edit",
        {"action": "set_warehouse", "warehouse": "A", "enabled": False},
        "wh-reload2",
    )
    view = response.json()
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "pending"
    assert by_id["R1"]["deficit"] == {"CORD": 2}

    session_module.store.save()
    reloaded = session_module.SessionStore(session_module.store._path)
    view = reloaded.get("wh-reload2").view()
    assert view["warehouses"]["A"]["priority"] == 2
    assert view["warehouses"]["A"]["enabled"] is False
    by_id = {request["id"]: request for request in view["requests"]}
    assert by_id["R1"]["status"] == "pending"
    assert by_id["R1"]["deficit"] == {"CORD": 2}
