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


def load(name: str) -> dict:
    return json.loads((SETS / name).read_text(encoding="utf-8"))


def normalize(view: dict) -> dict:
    """Сводит ответ API к формату expected_*.json."""
    return {
        "requests": [
            {
                "id": request["id"],
                "status": request["status"],
                "shortages": request.get("deficit", {}),
            }
            for request in view["requests"]
        ],
        "free_stock": view["free_stock"],
        "summary": view["summary"],
    }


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
    assert normalize(response.json()) == load("expected_before_cancel.json")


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

    expected = load("expected_after_cancel_R101.json")
    assert normalize(data) == expected

    # Состояние после перезагрузки страницы должно совпадать с ответом отмены.
    response = post(client, "/api/v1/state", {}, "test-after")
    assert response.status_code == 200
    assert normalize(response.json()) == expected
