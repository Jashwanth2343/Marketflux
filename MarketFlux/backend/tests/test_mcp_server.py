"""Unit tests for the MarketFlux MCP server v0.1 and scoped API keys."""
import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mcp_keys  # noqa: E402
import mcp_server  # noqa: E402
from vnext import alpaca_client  # noqa: E402


def _setup():
    mcp_keys.reset_memory_store()


def test_key_lifecycle_hash_only_and_revoke():
    _setup()
    created = asyncio.run(mcp_keys.create_key(
        user_id="user-1",
        name="Claude Code",
        scopes=["read", "propose"],
        max_order_notional=2500,
        max_total_notional=10000,
        allowed_symbols=["nvda", "aapl"],
        expires_in_days=14,
    ))
    raw = created["key"]
    assert raw.startswith("mf_mcp_")
    assert "key_hash" not in created["meta"]
    assert created["meta"]["allowed_symbols"] == ["NVDA", "AAPL"]

    verified = asyncio.run(mcp_keys.verify_key(raw))
    assert verified is not None
    assert verified["user_id"] == "user-1"

    assert asyncio.run(mcp_keys.verify_key("mf_mcp_wrong")) is None

    revoked = asyncio.run(mcp_keys.revoke_key("user-1", created["meta"]["id"]))
    assert revoked is True
    assert asyncio.run(mcp_keys.verify_key(raw)) is None


def test_expired_key_is_rejected():
    _setup()
    created = asyncio.run(mcp_keys.create_key(user_id="u1", name="exp", scopes=["read"]))
    key_id = created["meta"]["id"]
    mcp_keys._mem_keys[key_id]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert asyncio.run(mcp_keys.verify_key(created["key"])) is None


def test_guardrails_and_atomic_budget_enforcement():
    _setup()
    created = asyncio.run(mcp_keys.create_key(
        user_id="u1",
        name="auto-paper",
        scopes=["read", "paper_trade"],
        max_order_notional=1000,
        max_total_notional=1500,
        allowed_symbols=["AAPL"],
    ))
    meta = created["meta"]

    assert "allowlist" in mcp_keys.check_trade_guardrails(meta, symbol="TSLA", notional=100)
    assert "per-order cap" in mcp_keys.check_trade_guardrails(meta, symbol="AAPL", notional=1200)
    assert mcp_keys.check_trade_guardrails(meta, symbol="AAPL", notional=900) is None

    assert asyncio.run(mcp_keys.reserve_notional(meta["id"], 900)) is True
    assert asyncio.run(mcp_keys.reserve_notional(meta["id"], 700)) is False
    asyncio.run(mcp_keys.release_notional(meta["id"], 900))
    assert asyncio.run(mcp_keys.reserve_notional(meta["id"], 900)) is True


def test_mcp_http_lifecycle_and_scope_enforcement():
    _setup()
    app = FastAPI()

    async def fake_user(_req):
        return {"user_id": "user-42"}

    app.include_router(mcp_server.build_mcp_router(None, fake_user))
    client = TestClient(app)

    # Create a read-only key.
    resp = client.post("/api/mcp/keys", json={"name": "ReadOnly", "scopes": ["read"]})
    assert resp.status_code == 200
    raw_key = resp.json()["key"]

    # Unauthorized without key.
    assert client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401

    headers = {"Authorization": f"Bearer {raw_key}"}

    init = client.post("/api/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {},
    })
    assert init.status_code == 200
    assert init.json()["result"]["protocolVersion"] == mcp_server.MCP_PROTOCOL_VERSION

    # Read-only key only sees read tools (never execute/propose).
    tools_resp = client.post("/api/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": 2, "method": "tools/list",
    })
    tool_names = [t["name"] for t in tools_resp.json()["result"]["tools"]]
    assert "mf_compliance_precheck" in tool_names
    assert "mf_execute_paper_trade" not in tool_names
    assert "mf_propose_paper_trade" not in tool_names

    # Calling a write tool with a read-only key is rejected cleanly.
    denied = client.post("/api/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "mf_execute_paper_trade", "arguments": {"symbol": "AAPL", "side": "buy", "quantity": 1}},
    })
    assert denied.json()["result"]["isError"] is True
    payload = json.loads(denied.json()["result"]["content"][0]["text"])
    assert "Scope denied" in payload["error"]

    # Calling compliance precheck works and writes an audit record.
    with patch.object(mcp_server.trading, "get_pretrade_snapshot", return_value={
        "account": {"equity": "100000", "buying_power": "100000"},
        "positions": [],
        "price": 200.0,
    }):
        chk = client.post("/api/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "mf_compliance_precheck", "arguments": {"symbol": "AAPL", "side": "buy", "quantity": 10}},
        })
    assert chk.json()["result"]["isError"] is False
    parsed = json.loads(chk.json()["result"]["content"][0]["text"])
    assert parsed["compliance"]["decision"] == "PASS"

    audit = client.get("/api/mcp/audit").json()
    assert audit["count"] == 2
