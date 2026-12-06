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
from src.core.session import minimum_cover  # noqa: E402

session_module = importlib.import_module("src.core.session")
SETS = ROOT / "tests" / "sets"
EXPECTED = ROOT / "tests" / "expected"


def load(name: str) -> dict:
    return json.loads((SETS / name).read_text(encoding="utf-8"))


def load_expected(name: str) -> dict:
    return json.loads((EXPECTED / name).read_text(encoding="utf-8"))


def assert_export(actual: dict, expected: dict) -> None:
    """Экспорт совпадает с эталоном: значения и порядок ключей/заявок."""
    assert actual == expected
    assert json.dumps(actual, ensure_ascii=False) == json.dumps(
        expected, ensure_ascii=False
    )


def post(client: TestClient, path: str, payload: dict, session_id: str):
    return client.post(path, json=payload, headers={"X-Session-Id": session_id})


@pytest.fixture()
def client(tmp_path, monkeypatch):
    # Не трогаем рабочий data/sessions.json во время тестов.
    monkeypatch.setattr(session_module.store, "_path", str(tmp_path / "sessions.json"))
    session_module.store._sessions.clear()
    with TestClient(src.app) as test_client:
        yield test_client


def test_demo_before_cancel(client):
    response = post(client, "/api/v1/upload", load("demo.json"), "test-before")
    assert response.status_code == 200
    assert "error" not in response.json()

    response = post(client, "/api/v1/distribute", {}, "test-before")
    assert response.status_code == 200
    by_id = {request["id"]: request for request in response.json()["requests"]}
    assert {rid: r["status"] for rid, r in by_id.items()} == {
        "R101": "reserved",
        "R102": "pending",
        "R103": "reserved",
        "R104": "reserved",
    }
    assert by_id["R102"]["deficit"] == {"CORD": 2, "ONT": 2}

    # Выгрузка совпадает с эталоном жюри до отмены.
    expected = load_expected("expected_before_cancel.json")
    response = post(client, "/api/v1/export", {}, "test-before")
    assert response.status_code == 200
    assert_export(response.json(), expected)

    # Файл, который скачивает интерфейс (JSON.stringify(data, null, 2)),
    # совпадает с эталоном байт-в-байт (с точностью до финального перевода строки).
    downloaded = json.dumps(response.json(), ensure_ascii=False, indent=2)
    reference_text = (EXPECTED / "expected_before_cancel.json").read_text(encoding="utf-8")
    assert downloaded == reference_text.rstrip("\n")


def test_demo_after_cancel_r101(client):
    response = post(client, "/api/v1/upload", load("demo.json"), "test-after")
    assert response.status_code == 200
    assert "error" not in response.json()

    response = post(client, "/api/v1/edit", {"request_id": "R101"}, "test-after")
    assert response.status_code == 200
    data = response.json()
    assert data["cancelled"] == "R101"

    cancelled = next(request for request in data["requests"] if request["id"] == "R101")
    assert cancelled["status"] == "cancelled"
    assert cancelled["reserved"] == {}
    assert cancelled["deficit"] == {}

    expected = load_expected("expected_after_cancel_R101.json")
    response = post(client, "/api/v1/export", {}, "test-after")
    assert response.status_code == 200
    assert_export(response.json(), expected)

    downloaded = json.dumps(response.json(), ensure_ascii=False, indent=2)
    reference_text = (EXPECTED / "expected_after_cancel_R101.json").read_text(encoding="utf-8")
    assert downloaded == reference_text.rstrip("\n")

    # Состояние после перезагрузки страницы должно совпадать с ответом отмены.
    response = post(client, "/api/v1/state", {}, "test-after")
    assert response.status_code == 200
    by_id = {request["id"]: request for request in response.json()["requests"]}
    assert {rid: r["status"] for rid, r in by_id.items()} == {
        "R101": "cancelled",
        "R102": "reserved",
        "R103": "reserved",
        "R104": "reserved",
    }
    assert response.json()["free_stock"] == expected["free_stock"]

    # Рестарт сервера: выгрузка из восстановленной сессии совпадает с эталоном.
    session_module.store.save()
    reloaded = session_module.SessionStore(session_module.store._path)
    assert_export(reloaded.get("test-after").export(), expected)


def test_demo_restore_r101(client):
    response = post(client, "/api/v1/upload", load("demo.json"), "test-restore")
    assert response.status_code == 200
    assert "error" not in response.json()

    response = post(client, "/api/v1/edit", {"request_id": "R101"}, "test-restore")
    assert response.status_code == 200
    assert response.json()["cancelled"] == "R101"

    # Чтобы вернуть R101, достаточно вытеснить R102 — он получил
    # материалы R101 после отмены и имеет тот же приоритет, но больший id.
    response = post(
        client,
        "/api/v1/edit",
        {"action": "restore_plan", "request_id": "R101"},
        "test-restore",
    )
    assert response.status_code == 200
    assert response.json() == {"request_id": "R101", "displace": ["R102"]}

    response = post(
        client,
        "/api/v1/edit",
        {"action": "restore", "request_id": "R101"},
        "test-restore",
    )
    assert response.status_code == 200
    data = response.json()
    assert data["restored"] == "R101"
    assert data["displaced"] == ["R102"]

    by_id = {request["id"]: request for request in data["requests"]}
    assert by_id["R101"]["status"] == "reserved"
    assert by_id["R101"]["reserved"] == {"CORD": 2, "ONT": 3}
    assert by_id["R101"]["deficit"] == {}
    # Вытесненная R102 не отменена, а перешла в ожидание: она остаётся
    # в распределении и получит материалы, когда они освободятся.
    assert by_id["R102"]["status"] == "pending"
    assert by_id["R102"]["reserved"] == {}
    assert by_id["R102"]["deficit"] == {"CORD": 2, "ONT": 2}
    assert data["free_stock"] == {"ADAPTER": 1, "CORD": 2, "ONT": 2}
    assert data["summary"] == {
        "total": 4,
        "reserved": 3,
        "pending": 1,
        "cancelled": 0,
    }

    # Состояние после перезагрузки страницы сохраняет восстановленный резерв.
    response = post(client, "/api/v1/state", {}, "test-restore")
    assert response.status_code == 200
    assert {r["id"]: r["status"] for r in response.json()["requests"]} == {
        "R103": "reserved",
        "R101": "reserved",
        "R102": "pending",
        "R104": "reserved",
    }


def test_restore_without_cancellations(client):
    dataset = {
        "stock": {"A": 5},
        "requests": [{"id": "R1", "priority": 1, "items": {"A": 2}}],
    }
    response = post(client, "/api/v1/upload", dataset, "test-restore-free")
    assert response.status_code == 200
    response = post(client, "/api/v1/edit", {"request_id": "R1"}, "test-restore-free")
    assert response.status_code == 200

    response = post(
        client,
        "/api/v1/edit",
        {"action": "restore_plan", "request_id": "R1"},
        "test-restore-free",
    )
    assert response.status_code == 200
    assert response.json() == {"request_id": "R1", "displace": []}

    response = post(
        client,
        "/api/v1/edit",
        {"action": "restore", "request_id": "R1"},
        "test-restore-free",
    )
    assert response.status_code == 200
    data = response.json()
    assert data["restored"] == "R1"
    assert data["displaced"] == []
    assert data["free_stock"] == {"A": 3}


def test_restore_impossible_when_stock_shrank(client):
    dataset = {
        "stock": {"A": 5},
        "requests": [{"id": "R1", "priority": 1, "items": {"A": 2}}],
    }
    response = post(client, "/api/v1/upload", dataset, "test-restore-impossible")
    assert response.status_code == 200
    response = post(
        client,
        "/api/v1/edit",
        {"request_id": "R1"},
        "test-restore-impossible",
    )
    assert response.status_code == 200
    response = post(
        client,
        "/api/v1/edit",
        {"action": "set_stock", "code": "A", "qty": 1},
        "test-restore-impossible",
    )
    assert response.status_code == 200

    response = post(
        client,
        "/api/v1/edit",
        {"action": "restore_plan", "request_id": "R1"},
        "test-restore-impossible",
    )
    assert response.status_code == 200
    assert response.json()["error"] == "cannot_restore"

    response = post(
        client,
        "/api/v1/edit",
        {"action": "restore", "request_id": "R1"},
        "test-restore-impossible",
    )
    assert response.status_code == 200
    assert response.json()["error"] == "cannot_restore"


def test_upload_accepts_free_stock(client):
    dataset = {
        "free_stock": {"A": 5},
        "requests": [{"id": "R1", "priority": 1, "items": {"A": 2}}],
    }
    response = post(client, "/api/v1/upload", dataset, "test-free-stock")
    assert response.status_code == 200
    data = response.json()
    assert "error" not in data
    assert data["stock"] == {"A": 5}
    assert data["free_stock"] == {"A": 3}
    assert data["requests"][0]["status"] == "reserved"


def test_upload_sums_stock_and_free_stock(client):
    dataset = {
        "stock": {"A": 2, "B": 1},
        "free_stock": {"A": 3, "C": 4},
        "requests": [{"id": "R1", "priority": 1, "items": {"A": 4}}],
    }
    response = post(client, "/api/v1/upload", dataset, "test-both-stocks")
    assert response.status_code == 200
    data = response.json()
    assert "error" not in data
    assert data["stock"] == {"A": 5, "B": 1, "C": 4}
    assert data["free_stock"] == {"A": 1, "B": 1, "C": 4}
    assert data["requests"][0]["reserved"] == {"A": 4}


def test_upload_requires_stock_or_free_stock(client):
    response = post(
        client,
        "/api/v1/upload",
        {"requests": []},
        "test-no-stock",
    )
    assert response.status_code == 200
    data = response.json()
    assert data["error"] == "missing_key"
    assert data["params"]["key"] == "stock или free_stock"


def test_upload_rejects_non_object_free_stock(client):
    response = post(
        client,
        "/api/v1/upload",
        {"free_stock": [], "requests": []},
        "test-bad-free-stock",
    )
    assert response.status_code == 200
    assert response.json()["error"] == "free_stock_not_object"


def test_session_load_merges_stock_fields():
    sess = session_module.Session()
    view = sess.load(
        {
            "stock": {"A": 1},
            "free_stock": {"A": 2, "B": 3},
            "requests": [],
        }
    )
    assert view["stock"] == {"A": 3, "B": 3}


def test_minimum_cover_prefers_smaller_plan():
    # Два резерва по 3 и один на 2: минимум — два резерва, а не три.
    assert minimum_cover(
        {"A": 5},
        [("R1", {"A": 3}), ("R2", {"A": 3}), ("R3", {"A": 2})],
    ) == ["R1", "R3"]

    # Одинаковый размер: выбираем набор, освобождающий меньше материалов.
    assert minimum_cover(
        {"A": 3},
        [("LOW", {"A": 3, "B": 5}), ("HIGH", {"A": 3})],
    ) == ["HIGH"]

    assert minimum_cover({"A": 1}, [("R1", {"B": 2})]) is None


def test_restore_forced_target_survives_reload(client):
    dataset = {
        "stock": {"M0": 7},
        "requests": [
            {"id": "R00", "priority": 1, "items": {"M0": 4}},
            {"id": "R01", "priority": 3, "items": {"M0": 5}},
            {"id": "R02", "priority": 3, "items": {"M0": 5}},
            {"id": "R03", "priority": 3, "items": {"M0": 1}},
            {"id": "R04", "priority": 2, "items": {"M0": 2}},
            {"id": "R05", "priority": 3, "items": {"M0": 5}},
            {"id": "R06", "priority": 3, "items": {"M0": 2}},
            {"id": "R07", "priority": 1, "items": {"M0": 5}},
            {"id": "R08", "priority": 1, "items": {"M0": 3}},
            {"id": "R09", "priority": 1, "items": {"M0": 1}},
        ],
    }
    response = post(client, "/api/v1/upload", dataset, "test-restore-forced")
    assert response.status_code == 200
    response = post(
        client,
        "/api/v1/edit",
        {"request_id": "R08"},
        "test-restore-forced",
    )
    assert response.status_code == 200

    # R00 занимает материалы, которых не хватает R08, поэтому план
    # восстановления вытесняет его. Резерв R08 выдаётся вне очереди
    # (forced) — и сохраняется после перезагрузки.
    response = post(
        client,
        "/api/v1/edit",
        {"action": "restore_plan", "request_id": "R08"},
        "test-restore-forced",
    )
    assert response.status_code == 200
    assert response.json() == {"request_id": "R08", "displace": ["R00"]}

    response = post(
        client,
        "/api/v1/edit",
        {"action": "restore", "request_id": "R08"},
        "test-restore-forced",
    )
    assert response.status_code == 200
    data = response.json()
    assert data["restored"] == "R08"
    # После перераспределения запас 7 снова делится: 3 забирает R08 и 4
    # возвращает себе R00, поэтому лишились резервов R04 и R09, а R00 — нет.
    assert data["displaced"] == ["R04", "R09"]
    by_id = {request["id"]: request for request in data["requests"]}
    assert by_id["R08"]["status"] == "reserved"
    assert by_id["R08"]["reserved"] == {"M0": 3}
    assert by_id["R00"]["status"] == "reserved"
    assert by_id["R00"]["reserved"] == {"M0": 4}
    assert by_id["R07"]["status"] == "pending"

    expected = {
        "R00": "reserved",
        "R07": "pending",
        "R08": "reserved",
        "R09": "pending",
        "R04": "pending",
        "R01": "pending",
        "R02": "pending",
        "R03": "pending",
        "R05": "pending",
        "R06": "pending",
    }
    response = post(client, "/api/v1/state", {}, "test-restore-forced")
    assert response.status_code == 200
    assert {r["id"]: r["status"] for r in response.json()["requests"]} == expected

    # Настоящая перезагрузка с диска: forced-резерв должен сохраниться.
    saved = json.loads(
        Path(session_module.store._path).read_text(encoding="utf-8")
    )
    assert saved["test-restore-forced"]["forced"] == ["R08"]
    reloaded = session_module.SessionStore(session_module.store._path)
    view = reloaded.get("test-restore-forced").view()
    assert {r["id"]: r["status"] for r in view["requests"]} == expected
