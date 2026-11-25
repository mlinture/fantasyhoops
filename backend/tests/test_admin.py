"""D64: /api/admin needs an admin session; the key is checked server-side and never stored in the cookie."""

from fastapi.testclient import TestClient


def test_admin_endpoints_need_a_session(db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("FH_ADMIN_TOKEN", "test-key")
    from fh.api.main import app
    c = TestClient(app)
    for path in ("/api/admin/ingestion-health", "/api/admin/status-flags", "/api/admin/id-map-review"):
        assert c.get(path).status_code == 401
    assert c.post("/api/admin/players/1/availability-override", json={"status": "season"}).status_code == 401
    assert c.get("/api/admin/session").json() == {"admin": False}
    assert c.post("/api/admin/login", json={"token": "wrong"}).status_code == 401
    r = c.post("/api/admin/login", json={"token": "test-key"})
    assert r.status_code == 200 and "test-key" not in r.headers.get("set-cookie", "")
    assert c.get("/api/admin/session").json() == {"admin": True}
    assert c.get("/api/admin/status-flags").status_code == 200
    c.post("/api/admin/logout")
    assert c.get("/api/admin/status-flags").status_code == 401
