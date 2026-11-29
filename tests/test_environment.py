from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from kindle_export.config import APP_ENV, APP_VERSION, data_dir_for_environment
from kindle_export.server import app


def test_development_and_production_data_directories_are_separate(tmp_path: Path) -> None:
    dev_dir = data_dir_for_environment(tmp_path, "dev")
    prod_dir = data_dir_for_environment(tmp_path, "prod")

    assert dev_dir == tmp_path / "data-dev"
    assert prod_dir == tmp_path / "data"
    assert dev_dir != prod_dir


def test_health_endpoint_reports_current_environment_and_version() -> None:
    response = TestClient(app).get("/api/health")

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "service": "moneta",
        "env": APP_ENV,
        "version": APP_VERSION,
    }
