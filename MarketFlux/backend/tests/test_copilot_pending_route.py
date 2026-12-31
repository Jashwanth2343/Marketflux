from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

import copilot_router
import copilot_trades


def _client(authenticated=True):
    async def current_user(request):
        return {"user_id": "user-1"} if authenticated else None

    app = FastAPI()
    app.include_router(copilot_router.build_copilot_router(db=object(), get_current_user=current_user))
    return app, TestClient(app)


def test_pending_trades_has_one_route_and_returns_items(monkeypatch):
    rows = [{"id": "trade-1", "status": "pending"}]
    listing = AsyncMock(return_value=rows)
    monkeypatch.setattr(copilot_trades, "list_pending", listing)
    _, client = _client()
    router = copilot_router.build_copilot_router(db=object(), get_current_user=AsyncMock())

    routes = [
        r for r in router.routes
        if getattr(r, "path", None) == "/api/copilot/trades/pending" and "GET" in getattr(r, "methods", set())
    ]
    assert len(routes) == 1
    response = client.get("/api/copilot/trades/pending")
    assert response.status_code == 200
    assert response.json() == {"items": rows}
    assert listing.await_count == 1
    assert listing.await_args.args[1] == "user-1"


def test_pending_trades_requires_auth_in_production(monkeypatch):
    listing = AsyncMock(return_value=[])
    monkeypatch.setattr(copilot_trades, "list_pending", listing)
    monkeypatch.setattr(copilot_router, "is_development", lambda: False)
    _, client = _client(authenticated=False)

    response = client.get("/api/copilot/trades/pending")
    assert response.status_code == 401
    listing.assert_not_awaited()
