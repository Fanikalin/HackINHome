"""Повышение приоритета ожидающих заявок и правка заявки через /api/v1/edit."""

import importlib
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import src  # noqa: E402

session_module = importlib.import_module("src.core.session")


def post(client, path, payload, session_id):
    return client.post(path, json=payload, headers={"X-Session-Id": session_id}).json()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(session_module.store, "_path", str(tmp_path / "sessions.json"))
    session_module.store._sessions.clear()
    with TestClient(src.app) as test_client:
        yield test_client


def upload(client, dataset, sid):
    return post(client, "/api/v1/upload", dataset, sid)


def test_boost_minimal_change_and_flag(client):
    dataset = {
        "stock": {"A": 2},
        "requests": [
            {"id": "R1", "priority": 2, "items": {"A": 1}},
            {"id": "R2", "priority": 4, "items": {"A": 1}},
            {"id": "R3", "priority": 5, "items": {"A": 1}},
        ],
    }
    view = upload(client, dataset, "boost-min")
    by_id = {r["id"]: r for r in view["requests"]}
    assert by_id["R3"]["status"] == "pending"
    assert by_id["R3"]["can_boost"] is True
    # зарезервированным и отменённым кнопка не нужна
    assert by_id["R1"]["can_boost"] is False

    result = post(client, "/api/v1/edit", {"action": "boost_priority", "request_id": "R3"}, "boost-min")
    # минимальное повышение: приоритет 3 (раньше R2), а не 1
    assert result["priority"] == 2  # после нормализации (минимум был 2)
    by_id = {r["id"]: r for r in result["requests"]}
    assert by_id["R3"]["status"] == "reserved"
    assert by_id["R2"]["status"] == "pending"
    # нормализация: из каждого приоритета вычтен (минимум - 1)
    assert {r["id"]: r["priority"] for r in result["requests"]} == {
        "R1": 1, "R2": 3, "R3": 2,
    }


def test_boost_impossible_when_structural_shortage(client):
    dataset = {
        "stock": {"A": 1},
        "requests": [
            {"id": "R1", "priority": 1, "items": {"A": 2}},
            {"id": "R2", "priority": 3, "items": {"A": 2}},
        ],
    }
    view = upload(client, dataset, "boost-no")
    by_id = {r["id"]: r for r in view["requests"]}
    assert by_id["R2"]["can_boost"] is False
    result = post(client, "/api/v1/edit", {"action": "boost_priority", "request_id": "R2"}, "boost-no")
    assert result["error"] == "boost_impossible"


def test_boost_hidden_at_top_priority(client):
    dataset = {
        "stock": {"A": 1},
        "requests": [
            {"id": "R1", "priority": 1, "items": {"A": 1}},
            {"id": "R2", "priority": 1, "items": {"A": 1}},
        ],
    }
    view = upload(client, dataset, "boost-top")
    by_id = {r["id"]: r for r in view["requests"]}
    assert by_id["R2"]["status"] == "pending"
    assert by_id["R2"]["can_boost"] is False
    result = post(client, "/api/v1/edit", {"action": "boost_priority", "request_id": "R2"}, "boost-top")
    assert result["error"] == "boost_impossible"


def test_boost_not_pending(client):
    dataset = {"stock": {"A": 1}, "requests": [{"id": "R1", "priority": 2, "items": {"A": 1}}]}
    upload(client, dataset, "boost-reserved")
    result = post(client, "/api/v1/edit", {"action": "boost_priority", "request_id": "R1"}, "boost-reserved")
    assert result["error"] == "not_pending"


def test_edit_request_priority_and_items(client):
    dataset = {
        "stock": {"A": 2},
        "requests": [
            {"id": "R1", "priority": 1, "items": {"A": 1}},
            {"id": "R2", "priority": 3, "items": {"A": 1}},
        ],
    }
    upload(client, dataset, "edit-req")
    result = post(
        client,
        "/api/v1/edit",
        {"action": "edit_request", "request_id": "R2", "priority": 1, "items": {"A": 1, "B": 2}},
        "edit-req",
    )
    by_id = {r["id"]: r for r in result["requests"]}
    assert by_id["R2"]["priority"] == 1
    assert by_id["R2"]["items"] == {"A": 1, "B": 2}
    # неизвестный материал создан с нулевым остатком
    assert result["stock"]["B"] == 0
    # при равном приоритете решает id: R1 обработан раньше и забрал A
    assert by_id["R1"]["status"] == "reserved"
    assert by_id["R2"]["status"] == "pending"


def test_edit_request_validation(client):
    dataset = {"stock": {"A": 2}, "requests": [{"id": "R1", "priority": 1, "items": {"A": 1}}]}
    upload(client, dataset, "edit-bad")
    result = post(
        client,
        "/api/v1/edit",
        {"action": "edit_request", "request_id": "R1", "priority": 0},
        "edit-bad",
    )
    assert result["error"] == "edit_invalid_priority"
    result = post(
        client,
        "/api/v1/edit",
        {"action": "edit_request", "request_id": "R1", "items": {"A": 0}},
        "edit-bad",
    )
    assert result["error"] == "edit_invalid_item_qty"
    result = post(
        client,
        "/api/v1/edit",
        {"action": "edit_request", "request_id": "R9", "priority": 2},
        "edit-bad",
    )
    assert result["error"] == "unknown_request"


def test_export_has_no_boost_flags(client):
    dataset = {"stock": {"A": 1}, "requests": [{"id": "R1", "priority": 2, "items": {"A": 1}}]}
    upload(client, dataset, "export-clean")
    data = post(client, "/api/v1/export", {}, "export-clean")
    assert all("can_boost" not in r for r in data["requests"])


def test_delete_request_frees_materials(client):
    dataset = {
        "stock": {"A": 2},
        "requests": [
            {"id": "R1", "priority": 1, "items": {"A": 2}},
            {"id": "R2", "priority": 2, "items": {"A": 2}},
        ],
    }
    upload(client, dataset, "delete-req")
    result = post(
        client,
        "/api/v1/edit",
        {"action": "delete_request", "request_id": "R1"},
        "delete-req",
    )
    assert [r["id"] for r in result["requests"]] == ["R2"]
    assert result["free_stock"]["A"] == 0
    by_id = {r["id"]: r for r in result["requests"]}
    assert by_id["R2"]["status"] == "reserved"

    missing = post(
        client,
        "/api/v1/edit",
        {"action": "delete_request", "request_id": "R1"},
        "delete-req",
    )
    assert missing["error"] == "unknown_request"


def test_delete_stock_removes_resource_only(client):
    dataset = {
        "stock": {"A": 2, "B": 1},
        "requests": [{"id": "R1", "priority": 1, "items": {"A": 1, "B": 1}}],
    }
    upload(client, dataset, "delete-stock")
    result = post(
        client,
        "/api/v1/edit",
        {"action": "delete_stock", "code": "B"},
        "delete-stock",
    )
    assert result["stock"] == {"A": 2}
    # позиция заявки сохраняется, но ресурса на складе больше нет — заявка ждёт
    assert result["requests"][0]["items"] == {"A": 1, "B": 1}
    assert result["requests"][0]["status"] == "pending"

    missing = post(
        client,
        "/api/v1/edit",
        {"action": "delete_stock", "code": "B"},
        "delete-stock",
    )
    assert missing["error"] == "unknown_resource"


def test_edit_request_changes_id(client):
    dataset = {
        "stock": {"A": 2},
        "requests": [
            {"id": "R1", "priority": 1, "items": {"A": 1}},
            {"id": "R2", "priority": 2, "items": {"A": 1}},
        ],
    }
    upload(client, dataset, "rename-req")
    result = post(
        client,
        "/api/v1/edit",
        {"action": "edit_request", "request_id": "R1", "new_id": "R10"},
        "rename-req",
    )
    assert [r["id"] for r in result["requests"]] == ["R10", "R2"]
    by_id = {r["id"]: r for r in result["requests"]}
    assert by_id["R10"]["status"] == "reserved"

    conflict = post(
        client,
        "/api/v1/edit",
        {"action": "edit_request", "request_id": "R10", "new_id": "R2"},
        "rename-req",
    )
    assert conflict["error"] == "request_exists"

    invalid = post(
        client,
        "/api/v1/edit",
        {"action": "edit_request", "request_id": "R10", "new_id": "  "},
        "rename-req",
    )
    assert invalid["error"] == "edit_invalid_id"
