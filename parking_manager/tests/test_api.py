"""API tests. They need FastAPI + httpx (pip install -r requirements.txt)."""
import importlib
import os
import sys

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PARKING_DATA", str(tmp_path / "api.json"))
    import main
    importlib.reload(main)           # re-create the lot with the temp data file
    return TestClient(main.app)


def test_home_page_and_docs(client):
    assert client.get("/").status_code == 200
    assert client.get("/docs").status_code == 200


def test_entry_then_exit_flow(client):
    r = client.post("/api/vehicles/entry", json={"plate": "MH01AB1234", "vehicle_type": "Car"})
    assert r.status_code == 201 and r.json()["slot"] == "C1"
    assert client.get("/api/vehicles").json()[0]["plate"] == "MH01AB1234"
    assert client.get("/api/vehicles/MH01AB1234/estimate").status_code == 200
    r = client.post("/api/vehicles/MH01AB1234/exit", json={"payment": "UPI"})
    assert r.status_code == 200 and r.json()["payment"] == "UPI"
    assert client.get("/api/receipts/1").json()["plate"] == "MH01AB1234"


def test_validation_errors(client):
    assert client.post("/api/vehicles/entry", json={"plate": "", "vehicle_type": "Car"}).status_code == 400
    assert client.post("/api/vehicles/entry", json={"plate": "MH01AB1234"}).status_code == 422
    assert client.post("/api/vehicles/MH09ZZ9999/exit", json={}).status_code == 404
    client.post("/api/vehicles/entry", json={"plate": "MH01AB1234", "vehicle_type": "Car"})
    assert client.post("/api/vehicles/entry", json={"plate": "MH01AB1234", "vehicle_type": "Car"}).status_code == 409


def test_csv_export_stats_passes_settings(client):
    client.post("/api/vehicles/entry", json={"plate": "MH01AB1234", "vehicle_type": "Bike"})
    client.post("/api/vehicles/MH01AB1234/exit", json={})
    assert client.get("/api/receipts/export").headers["content-type"].startswith("text/csv")
    assert client.get("/api/stats").json()["vehicles_today"] == 1
    assert client.post("/api/passes", json={"plate": "MH02CD5678", "days": 30}).status_code == 201
    assert client.delete("/api/passes/MH02CD5678").status_code == 204
    assert client.put("/api/settings", json={"rates": {"Car": 25}}).json()["rates"]["Car"] == 25
    assert client.put("/api/settings", json={"rates": {"Car": -1}}).status_code == 400
