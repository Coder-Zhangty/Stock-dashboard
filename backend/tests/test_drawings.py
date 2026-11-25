from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import SessionUser, get_current_user
from app.api.routes.drawings import router
from app.core import database


def test_drawing_isolation_and_tombstone(tmp_path, monkeypatch):
    monkeypatch.setattr(database.settings, "database_url", str(tmp_path / "test.db"))
    monkeypatch.setattr(database.settings, "upload_dir", str(tmp_path / "uploads"))
    database.init_db()
    with database.get_db() as conn:
        conn.executemany(
            "INSERT INTO users (id,name,email,password_hash,role,created_at) VALUES (?,?,?,?,?,?)",
            [(name, name, f"{name}@example.org", "test", "user", "2026-11-01") for name in ("one", "two")],
        )
    app = FastAPI()
    app.include_router(router)
    user = "one"
    app.dependency_overrides[get_current_user] = lambda: SessionUser(user, user, "", "user")
    client = TestClient(app)
    params = {"symbol": "NVDA", "market": "US"}
    original = params | {"drawing_id": "draw_1", "tool_type": "trend_line",
                         "points": [{"timestamp": 1780234200000, "price": 30}, {"timestamp": 1780235100000, "price": 35}],
                         "visible_timeframes": ["1D", "15m"]}
    headers = {"X-Workspace-Request": "1"}
    assert client.put("/api/drawings", json=original).status_code == 403
    assert client.put("/api/drawings", headers=headers, json=original).status_code == 204
    assert client.get("/api/drawings", params=params).json()[0]["visible_timeframes"] == ["1D", "15m"]
    user = "two"
    assert client.get("/api/drawings", params=params).json() == []
    assert client.delete("/api/drawings/draw_1", headers=headers, params=params).status_code == 204
    user = "one"
    assert client.get("/api/drawings", params=params).json()[0]["drawing_id"] == "draw_1"
    assert client.delete("/api/drawings/draw_1", headers=headers, params=params).status_code == 204
    assert client.put("/api/drawings?create_only=true", headers=headers, json=original).status_code == 204
    assert client.get("/api/drawings", params=params).json() == []
