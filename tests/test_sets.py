"""Прогон наборов tests/sets через API и сверка выгрузки с эталонной моделью.

Эталонная модель ниже реализована независимо от src: жадное распределение
по (приоритет, id), резерв только на всю заявку, отмена сохраняет резервы
других заявок и раздаёт освободившиеся материалы ожидающим (требования ТЗ).
Формат выгрузки — как в официальных эталонах tests/expected.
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

VALID_SETS = [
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


# ---------------------------------------------------------------------------
# Независимая эталонная модель
# ---------------------------------------------------------------------------


def reference_initial(dataset: dict) -> tuple[dict, dict]:
    """Жадное распределение по (приоритет, id); резерв только на всю заявку."""
    free = dict(dataset["stock"])
    for request in dataset["requests"]:
        for code in request["items"]:
            free.setdefault(code, 0)
    reserved: dict[str, dict] = {}
    for request in sorted(
        dataset["requests"], key=lambda r: (r["priority"], r["id"])
    ):
        items = request["items"]
        if all(free[code] >= qty for code, qty in items.items()):
            for code, qty in items.items():
                free[code] -= qty
            reserved[request["id"]] = dict(items)
    return free, reserved


def reference_cancel(
    dataset: dict, free: dict, reserved: dict, cancelled: set, request_id: str
) -> tuple[dict, dict, set]:
    """Отмена по ТЗ: резервы других сохраняются, освобождённое — ожидающим."""
    free = dict(free)
    reserved = {rid: dict(items) for rid, items in reserved.items()}
    for code, qty in reserved.pop(request_id).items():
        free[code] += qty
    cancelled = set(cancelled) | {request_id}
    waiting = [
        request
        for request in dataset["requests"]
        if request["id"] not in reserved and request["id"] not in cancelled
    ]
    for request in sorted(waiting, key=lambda r: (r["priority"], r["id"])):
        items = request["items"]
        if all(free[code] >= qty for code, qty in items.items()):
            for code, qty in items.items():
                free[code] -= qty
            reserved[request["id"]] = dict(items)
    return free, reserved, cancelled


def reference_export(
    dataset: dict, free: dict, reserved: dict, cancelled: set = frozenset()
) -> dict:
    """Выгрузка в формате эталонов: id по возрастанию, waiting/shortages."""
    by_id = {request["id"]: request for request in dataset["requests"]}
    requests = []
    for request_id in sorted(by_id):
        if request_id in cancelled:
            status, shortages = "cancelled", {}
        elif request_id in reserved:
            status, shortages = "reserved", {}
        else:
            status = "waiting"
            # позиции нормализуются по коду при импорте — как и в API
            shortages = {
                code: qty - free[code]
                for code, qty in sorted(by_id[request_id]["items"].items())
                if qty > free[code]
            }
        requests.append(
            {"id": request_id, "status": status, "shortages": shortages}
        )
    return {"requests": requests, "free_stock": dict(free)}


def assert_export(actual: dict, expected: dict) -> None:
    assert actual == expected
    # порядок ключей и заявок — как в эталоне (файл скачивается байт-в-байт)
    assert json.dumps(actual, ensure_ascii=False) == json.dumps(
        expected, ensure_ascii=False
    )


# ---------------------------------------------------------------------------
# Выгрузка после загрузки: каждый набор против эталонной модели
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", VALID_SETS)
def test_export_matches_reference(client, name):
    dataset = load_set(name)
    response = post(client, "/api/v1/upload", dataset, f"ref-{name}")
    assert response.status_code == 200
    assert "error" not in response.json()

    free, reserved = reference_initial(dataset)
    response = post(client, "/api/v1/export", {}, f"ref-{name}")
    assert response.status_code == 200
    assert_export(response.json(), reference_export(dataset, free, reserved))


@pytest.mark.parametrize("name", VALID_SETS)
def test_export_format_invariants(client, name):
    dataset = load_set(name)
    post(client, "/api/v1/upload", dataset, f"fmt-{name}")
    export = post(client, "/api/v1/export", {}, f"fmt-{name}").json()
    view = post(client, "/api/v1/state", {}, f"fmt-{name}").json()

    # ровно два ключа, как в эталонах жюри
    assert set(export) == {"requests", "free_stock"}
    ids = [request["id"] for request in export["requests"]]
    assert ids == sorted(ids)
    assert len(ids) == len(dataset["requests"])
    for request in export["requests"]:
        assert set(request) == {"id", "status", "shortages"}
        assert request["status"] in {"reserved", "waiting", "cancelled"}
        if request["status"] == "waiting":
            assert request["shortages"], "ожидающая заявка обязана иметь дефицит"
            assert all(
                isinstance(qty, int) and qty > 0
                for qty in request["shortages"].values()
            )
        else:
            assert request["shortages"] == {}

    # свободные остатки неотрицательны, порядок кодов — как во входном складе
    assert all(qty >= 0 for qty in export["free_stock"].values())
    stock_codes = list(dataset["stock"])
    assert list(export["free_stock"])[: len(stock_codes)] == stock_codes

    # закон сохранения: свободное + зарезервированное = исходный склад
    stock = dict(dataset["stock"])
    for request in dataset["requests"]:
        for code in request["items"]:
            stock.setdefault(code, 0)
    reserved_total: dict[str, int] = {}
    for request in view["requests"]:
        for code, qty in request["reserved"].items():
            reserved_total[code] = reserved_total.get(code, 0) + qty
    for code, qty in stock.items():
        assert export["free_stock"][code] + reserved_total.get(code, 0) == qty


@pytest.mark.parametrize("name", ["demo", "priority", "deficit", "big"])
def test_export_deterministic(client, name):
    dataset = load_set(name)
    post(client, "/api/v1/upload", dataset, f"det-a-{name}")
    first = post(client, "/api/v1/export", {}, f"det-a-{name}")
    post(client, "/api/v1/upload", dataset, f"det-b-{name}")
    second = post(client, "/api/v1/export", {}, f"det-b-{name}")
    # одинаковый вход -> байт-в-байт одинаковый результат
    assert first.text == second.text


# ---------------------------------------------------------------------------
# Отмена: освобождение, перераспределение среди ожидающих, сохранение резервов
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", VALID_SETS)
def test_cancel_every_reserved_request(client, name):
    dataset = load_set(name)
    free0, reserved0 = reference_initial(dataset)
    for request_id in sorted(reserved0):
        sid = f"cancel-{name}-{request_id}"
        response = post(client, "/api/v1/upload", dataset, sid)
        assert "error" not in response.json()

        response = post(client, "/api/v1/edit", {"request_id": request_id}, sid)
        assert response.status_code == 200
        assert response.json()["cancelled"] == request_id

        free, reserved, cancelled = reference_cancel(
            dataset, free0, reserved0, set(), request_id
        )
        export = post(client, "/api/v1/export", {}, sid).json()
        assert_export(export, reference_export(dataset, free, reserved, cancelled))

        # резервы других заявок сохранены в точности (ТЗ, критерий «Отмена»)
        view = post(client, "/api/v1/state", {}, sid).json()
        by_id = {request["id"]: request for request in view["requests"]}
        for other_id, items in reserved0.items():
            if other_id != request_id:
                assert by_id[other_id]["status"] == "reserved"
                assert by_id[other_id]["reserved"] == items
        assert by_id[request_id]["status"] == "cancelled"
        assert by_id[request_id]["reserved"] == {}
        assert by_id[request_id]["deficit"] == {}


def test_cancel_does_not_displace_other_reservation(client):
    # Регрессия: отмена R1 освобождает 1A; R2 нужно 2A — не хватает,
    # поэтому R3 сохраняет свой резерв, а не вытесняется ради R2.
    dataset = {
        "stock": {"A": 2},
        "requests": [
            {"id": "R1", "priority": 1, "items": {"A": 1}},
            {"id": "R2", "priority": 2, "items": {"A": 2}},
            {"id": "R3", "priority": 3, "items": {"A": 1}},
        ],
    }
    post(client, "/api/v1/upload", dataset, "cancel-regression")
    post(client, "/api/v1/edit", {"request_id": "R1"}, "cancel-regression")
    export = post(client, "/api/v1/export", {}, "cancel-regression").json()
    assert_export(
        export,
        {
            "requests": [
                {"id": "R1", "status": "cancelled", "shortages": {}},
                {"id": "R2", "status": "waiting", "shortages": {"A": 1}},
                {"id": "R3", "status": "reserved", "shortages": {}},
            ],
            "free_stock": {"A": 1},
        },
    )


def test_cancel_redistributes_to_waiting(client):
    # Отмена R1 освобождает 2A: ожидающая R2 получает резерв, R3 сохраняет свой.
    dataset = {
        "stock": {"A": 3},
        "requests": [
            {"id": "R1", "priority": 1, "items": {"A": 2}},
            {"id": "R2", "priority": 2, "items": {"A": 2}},
            {"id": "R3", "priority": 3, "items": {"A": 1}},
        ],
    }
    post(client, "/api/v1/upload", dataset, "cancel-redistribute")
    post(client, "/api/v1/edit", {"request_id": "R1"}, "cancel-redistribute")
    export = post(client, "/api/v1/export", {}, "cancel-redistribute").json()
    assert_export(
        export,
        {
            "requests": [
                {"id": "R1", "status": "cancelled", "shortages": {}},
                {"id": "R2", "status": "reserved", "shortages": {}},
                {"id": "R3", "status": "reserved", "shortages": {}},
            ],
            "free_stock": {"A": 0},
        },
    )


def test_cancel_unknown_and_not_reserved(client):
    dataset = load_set("demo")
    post(client, "/api/v1/upload", dataset, "cancel-errors")
    response = post(client, "/api/v1/edit", {"request_id": "NOPE"}, "cancel-errors")
    assert response.json()["error"] == "unknown_request"
    # R102 ожидает — отменять нечего
    response = post(client, "/api/v1/edit", {"request_id": "R102"}, "cancel-errors")
    assert response.json()["error"] == "no_reservation"
    # набор не изменился
    export = post(client, "/api/v1/export", {}, "cancel-errors").json()
    expected = json.loads(
        (EXPECTED / "expected_before_cancel.json").read_text(encoding="utf-8")
    )
    assert_export(export, expected)


def test_cancel_state_survives_reload(client):
    dataset = {
        "stock": {"A": 2},
        "requests": [
            {"id": "R1", "priority": 1, "items": {"A": 1}},
            {"id": "R2", "priority": 2, "items": {"A": 2}},
            {"id": "R3", "priority": 3, "items": {"A": 1}},
        ],
    }
    post(client, "/api/v1/upload", dataset, "cancel-reload")
    post(client, "/api/v1/edit", {"request_id": "R1"}, "cancel-reload")
    export = post(client, "/api/v1/export", {}, "cancel-reload").json()

    session_module.store.save()
    reloaded = session_module.SessionStore(session_module.store._path)
    assert_export(reloaded.get("cancel-reload").export(), export)


# ---------------------------------------------------------------------------
# Краевые наборы
# ---------------------------------------------------------------------------


def test_empty_set(client):
    response = post(client, "/api/v1/upload", load_set("empty"), "empty")
    assert response.status_code == 200
    assert "error" not in response.json()
    export = post(client, "/api/v1/export", {}, "empty").json()
    assert_export(export, {"requests": [], "free_stock": {}})


def test_boundary_set(client):
    dataset = load_set("boundary")
    post(client, "/api/v1/upload", dataset, "boundary")
    export = post(client, "/api/v1/export", {}, "boundary").json()
    assert_export(
        export,
        {
            "requests": [
                # пустая заявка обеспечивается всегда
                {"id": "R501", "status": "reserved", "shortages": {}},
                {"id": "R502", "status": "reserved", "shortages": {}},
                # материал X неизвестен складу — свободный остаток 0
                {"id": "R503", "status": "waiting", "shortages": {"X": 2}},
            ],
            "free_stock": {"A": 0, "B": 0, "X": 0},
        },
    )


def test_zero_stock_set(client):
    dataset = load_set("zero_stock")
    post(client, "/api/v1/upload", dataset, "zero-stock")
    export = post(client, "/api/v1/export", {}, "zero-stock").json()
    assert_export(
        export,
        {
            "requests": [
                {"id": "R401", "status": "waiting", "shortages": {"CORD": 1}},
                {"id": "R402", "status": "waiting", "shortages": {"ONT": 1}},
            ],
            "free_stock": {"CORD": 0, "ONT": 0},
        },
    )


def test_priority_set(client):
    # GPU 6: R303 (p1, 2) -> R301 (p2, 3) -> R305 (p2, 3, не хватает) -> R302 (p3, 4)
    dataset = load_set("priority")
    post(client, "/api/v1/upload", dataset, "priority")
    export = post(client, "/api/v1/export", {}, "priority").json()
    assert_export(
        export,
        {
            "requests": [
                {"id": "R301", "status": "reserved", "shortages": {}},
                {"id": "R302", "status": "waiting", "shortages": {"GPU": 3}},
                {"id": "R303", "status": "reserved", "shortages": {}},
                {"id": "R305", "status": "waiting", "shortages": {"GPU": 2}},
            ],
            "free_stock": {"GPU": 1},
        },
    )


# ---------------------------------------------------------------------------
# Импорт с ошибкой: причина указана, предыдущий набор сохранён
# ---------------------------------------------------------------------------


def test_invalid_upload_reports_reason_and_keeps_previous(client):
    post(client, "/api/v1/upload", load_set("demo"), "invalid-keep")
    response = post(client, "/api/v1/upload", load_set("invalid"), "invalid-keep")
    assert response.status_code == 200
    body = response.json()
    assert body["error"] == "invalid_stock_qty"
    assert body["params"]["material"] == "CORD"

    # предыдущий набор сохранён и выгружается как эталон до отмены
    export = post(client, "/api/v1/export", {}, "invalid-keep").json()
    expected = json.loads(
        (EXPECTED / "expected_before_cancel.json").read_text(encoding="utf-8")
    )
    assert_export(export, expected)


@pytest.mark.parametrize("payload", [[], "text", 42, True])
def test_invalid_upload_non_object_reports_reason_and_keeps_previous(client, payload):
    post(client, "/api/v1/upload", load_set("demo"), "invalid-non-object")
    response = post(client, "/api/v1/upload", payload, "invalid-non-object")
    assert response.status_code == 200
    assert response.json()["error"] == "not_an_object"

    # предыдущий набор сохранён
    export = post(client, "/api/v1/export", {}, "invalid-non-object").json()
    expected = json.loads(
        (EXPECTED / "expected_before_cancel.json").read_text(encoding="utf-8")
    )
    assert_export(export, expected)


def test_invalid_upload_without_previous(client):
    response = post(client, "/api/v1/upload", load_set("invalid"), "invalid-fresh")
    assert response.json()["error"] == "invalid_stock_qty"
    response = post(client, "/api/v1/export", {}, "invalid-fresh")
    assert response.json()["error"] == "no_dataset"


def test_export_without_dataset(client):
    response = post(client, "/api/v1/export", {}, "no-dataset")
    assert response.status_code == 200
    assert response.json()["error"] == "no_dataset"
