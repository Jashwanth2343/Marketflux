"""MarketFlux MCP Server v0.1 — bring your own AI to a glass-box quant desk.

Zero-extra-dependency JSON-RPC 2.0 implementation of the Model Context Protocol
(protocolVersion ``2025-03-26``). Exposes MarketFlux's core moat directly to
Claude, ChatGPT, Cursor, Claude Code, and Codex:

  Read tools (scope: ``read``)
    * mf_market_clock         — US session open/close timestamps
    * mf_get_price            — fast cached live price snapshot
    * mf_get_account          — paper account equity / cash / buying power
    * mf_get_positions        — open paper positions
    * mf_edgar_filings        — SEC EDGAR filing list for a ticker
    * mf_compliance_precheck  — deterministic Reg-T / PDT / concentration / wash-sale check
    * mf_run_backtest         — accelerated bar-by-bar DSL backtest engine
    * mf_get_ledger_stats     — Conviction Ledger hit rate & alpha vs SPY
    * mf_list_theses          — list tracked Conviction Ledger theses

  Propose tools (scope: ``propose``)
    * mf_log_thesis           — record a structured thesis + invalidation rule
    * mf_propose_paper_trade  — compliance-check + stage an approval-gated trade card

  Execution tools (scope: ``paper_trade``)
    * mf_execute_paper_trade  — enforce scoped key caps (per-order, cumulative,
                                allowlist, expiry, kill switch) + deterministic
                                compliance BLOCK chokepoint before Alpaca paper submit

Two transports:
  1. Streamable HTTP mounted inside FastAPI at ``POST /api/mcp`` with
     ``Authorization: Bearer mf_mcp_...`` plus key-management REST routes under
     ``/api/mcp/keys`` and ``/api/mcp/audit``.
  2. Local stdio CLI for Claude Code / Cursor / Claude Desktop:
       ./venv/bin/python mcp_server.py --stdio
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

import compliance_engine
import conviction_ledger as ledger
import copilot_trades
import copilot_trading_tools as trading
import mcp_keys
from vnext import alpaca_client

logger = logging.getLogger(__name__)

MCP_PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "marketflux-mcp", "version": "0.1.0"}


# ---------------------------------------------------------------------------
# Tool definitions (JSON Schema)
# ---------------------------------------------------------------------------
TOOL_SPECS: List[Dict[str, Any]] = [
    {
        "name": "mf_market_clock",
        "scope": "read",
        "description": "Check if the US equity market is open and when it next opens/closes.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "mf_get_price",
        "scope": "read",
        "description": "Get a fast cached latest price quote for a US equity ticker.",
        "inputSchema": {
            "type": "object",
            "properties": {"symbol": {"type": "string", "description": "Ticker symbol, e.g. NVDA"}},
            "required": ["symbol"],
        },
    },
    {
        "name": "mf_get_account",
        "scope": "read",
        "description": "Get the Alpaca paper account equity, cash, buying power, and daily P&L.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "mf_get_positions",
        "scope": "read",
        "description": "List all open positions in the Alpaca paper portfolio.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "mf_edgar_filings",
        "scope": "read",
        "description": "Fetch recent SEC EDGAR filings (10-K, 10-Q, 8-K, etc.) for a ticker.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "forms": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "minimum": 1, "maximum": 25},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "mf_compliance_precheck",
        "scope": "read",
        "description": (
            "Run MarketFlux's deterministic institutional pre-trade compliance engine "
            "(Reg-T buying power, FINRA PDT floor, single-name concentration, wash-sale, "
            "penny-stock liquidity, per-order notional cap). Returns PASS, WARN, or BLOCK."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "side": {"type": "string", "enum": ["buy", "sell"]},
                "quantity": {"type": "number", "exclusiveMinimum": 0},
                "order_type": {"type": "string", "enum": ["market", "limit"]},
                "limit_price": {"type": "number"},
            },
            "required": ["symbol", "side", "quantity"],
        },
    },
    {
        "name": "mf_run_backtest",
        "scope": "read",
        "description": "Run a bar-by-bar portfolio backtest using MarketFlux's strategy DSL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy": {"type": "object", "description": "Strategy DSL JSON object"},
                "start": {"type": "string", "description": "YYYY-MM-DD"},
                "end": {"type": "string", "description": "YYYY-MM-DD"},
                "initial_capital": {"type": "number", "default": 100000},
            },
            "required": ["strategy", "start", "end"],
        },
    },
    {
        "name": "mf_get_ledger_stats",
        "scope": "read",
        "description": "Get Conviction Ledger hit rate, average alpha vs SPY (pp), and grade counts.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "mf_list_theses",
        "scope": "read",
        "description": "List Conviction Ledger theses for the authenticated user.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["open", "closed", "invalidated"]},
                "agent_id": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
        },
    },
    {
        "name": "mf_log_thesis",
        "scope": "propose",
        "description": "Log a structured thesis with optional target and invalidation rules into the Conviction Ledger.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "direction": {"type": "string", "enum": ["long", "short"]},
                "rationale": {"type": "string"},
                "agent_id": {"type": "string", "default": "mcp-agent"},
                "entry_price": {"type": "number"},
                "price_target": {"type": "number"},
                "invalidation_price": {"type": "number"},
                "invalidation_date": {"type": "string"},
                "invalidation_notes": {"type": "string"},
            },
            "required": ["ticker", "rationale"],
        },
    },
    {
        "name": "mf_propose_paper_trade",
        "scope": "propose",
        "description": (
            "Run deterministic compliance checks and stage an approval-gated paper trade "
            "card in MarketFlux (human approves in UI before any execution)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "side": {"type": "string", "enum": ["buy", "sell"]},
                "quantity": {"type": "number", "exclusiveMinimum": 0},
                "order_type": {"type": "string", "enum": ["market", "limit"]},
                "limit_price": {"type": "number"},
                "time_in_force": {"type": "string", "enum": ["day", "gtc"]},
            },
            "required": ["symbol", "side", "quantity"],
        },
    },
    {
        "name": "mf_execute_paper_trade",
        "scope": "paper_trade",
        "description": (
            "Execute a paper order on Alpaca subject to BOTH this API key's hard caps "
            "(per-order, cumulative budget, symbol allowlist, expiry, revocation) AND "
            "MarketFlux's deterministic compliance BLOCK chokepoint."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "side": {"type": "string", "enum": ["buy", "sell"]},
                "quantity": {"type": "number", "exclusiveMinimum": 0},
                "order_type": {"type": "string", "enum": ["market", "limit"]},
                "limit_price": {"type": "number"},
                "time_in_force": {"type": "string", "enum": ["day", "gtc"]},
            },
            "required": ["symbol", "side", "quantity"],
        },
    },
]

_TOOL_BY_NAME = {t["name"]: t for t in TOOL_SPECS}


# ---------------------------------------------------------------------------
# Tool execution engine
# ---------------------------------------------------------------------------
async def _execute_tool(
    db,
    key_meta: Dict[str, Any],
    name: str,
    args: Dict[str, Any],
) -> tuple[Dict[str, Any], float]:
    """Execute one MCP tool under strict scope + risk checks.

    Returns ``(payload, notional_spent)``.
    """
    spec = _TOOL_BY_NAME.get(name)
    if not spec:
        return {"ok": False, "error": f"Unknown tool: {name}"}, 0.0

    required_scope = spec["scope"]
    scopes = set(key_meta.get("scopes") or [])
    if required_scope not in scopes:
        return {
            "ok": False,
            "error": f"Scope denied: tool '{name}' requires '{required_scope}' scope (key has {sorted(scopes)}).",
        }, 0.0

    user_id = key_meta["user_id"]

    if name == "mf_market_clock":
        return await asyncio.to_thread(trading.get_market_clock), 0.0

    if name == "mf_get_price":
        sym = str(args.get("symbol") or "").strip().upper()
        if not sym:
            return {"ok": False, "error": "symbol is required"}, 0.0
        price = await asyncio.to_thread(alpaca_client.get_latest_price, sym)
        return {"ok": price > 0, "symbol": sym, "price": price}, 0.0

    if name == "mf_get_account":
        return await asyncio.to_thread(trading.get_account_summary), 0.0

    if name == "mf_get_positions":
        return await asyncio.to_thread(trading.get_open_positions), 0.0

    if name == "mf_edgar_filings":
        import sec_filings
        sym = str(args.get("symbol") or "").strip().upper()
        forms = args.get("forms")
        limit = min(max(int(args.get("limit") or 10), 1), 25)
        items = await asyncio.to_thread(sec_filings.list_filings, sym, forms=forms, limit=limit)
        return {"ok": True, "symbol": sym, "items": items}, 0.0

    if name == "mf_compliance_precheck":
        sym = str(args.get("symbol") or "").strip().upper()
        snap = await asyncio.to_thread(trading.get_pretrade_snapshot, sym, True)
        order_type = str(args.get("order_type") or "market").lower()
        limit_price = float(args.get("limit_price") or 0.0)
        verdict = compliance_engine.pre_trade_check(
            symbol=sym,
            side=str(args.get("side") or "").lower(),
            quantity=float(args.get("quantity") or 0),
            est_price=limit_price if order_type == "limit" and limit_price > 0 else snap["price"],
            order_type=order_type,
            limit_price=limit_price,
            account=snap["account"],
            positions=snap["positions"],
        )
        return {"ok": True, "compliance": verdict}, 0.0

    if name == "mf_run_backtest":
        from backtest.runner import run_backtest
        strategy = args.get("strategy") or {}
        start = str(args.get("start") or "")
        end = str(args.get("end") or "")
        capital = float(args.get("initial_capital") or 100000.0)
        res = await asyncio.to_thread(
            run_backtest, strategy, start=start, end=end, initial_capital=capital
        )
        return {"ok": True, "result": res.as_dict() if hasattr(res, "as_dict") else res}, 0.0

    if name == "mf_get_ledger_stats":
        return {"ok": True, "stats": await ledger.get_stats(db, user_id)}, 0.0

    if name == "mf_list_theses":
        items = await ledger.list_theses(
            db, user_id,
            status=args.get("status"),
            agent_id=args.get("agent_id"),
            limit=int(args.get("limit") or 50),
        )
        return {"ok": True, "count": len(items), "items": items}, 0.0

    if name == "mf_log_thesis":
        res = await ledger.create_thesis(
            db,
            user_id=user_id,
            agent_id=str(args.get("agent_id") or "mcp-agent"),
            ticker=str(args.get("ticker") or ""),
            direction=str(args.get("direction") or "long"),
            rationale=str(args.get("rationale") or ""),
            source="mcp",
            entry_price=args.get("entry_price"),
            price_target=args.get("price_target"),
            invalidation_price=args.get("invalidation_price"),
            invalidation_date=args.get("invalidation_date"),
            invalidation_notes=str(args.get("invalidation_notes") or ""),
        )
        return res, 0.0

    if name == "mf_propose_paper_trade":
        sym = str(args.get("symbol") or "").strip().upper()
        side = str(args.get("side") or "").lower()
        qty = float(args.get("quantity") or 0)
        order_type = str(args.get("order_type") or "market").lower()
        limit_price = float(args.get("limit_price") or 0.0)
        tif = str(args.get("time_in_force") or "day").lower()

        snap = await asyncio.to_thread(trading.get_pretrade_snapshot, sym, True)
        px = limit_price if (order_type == "limit" and limit_price > 0) else snap["price"]
        verdict = compliance_engine.pre_trade_check(
            symbol=sym, side=side, quantity=qty, est_price=px,
            order_type=order_type, limit_price=limit_price,
            account=snap["account"], positions=snap["positions"],
        )
        if verdict.get("decision") == compliance_engine.BLOCK:
            return {"ok": False, "blocked": True, "error": verdict.get("summary"), "compliance": verdict}, 0.0
        staged = await copilot_trades.stage(db, user_id, "place_order", {
            "symbol": sym, "side": side, "quantity": qty,
            "order_type": order_type, "limit_price": limit_price,
            "time_in_force": tif,
        })
        return {**staged, "compliance": verdict}, 0.0

    if name == "mf_execute_paper_trade":
        sym = str(args.get("symbol") or "").strip().upper()
        side = str(args.get("side") or "").lower()
        qty = float(args.get("quantity") or 0)
        order_type = str(args.get("order_type") or "market").lower()
        limit_price = float(args.get("limit_price") or 0.0)
        tif = str(args.get("time_in_force") or "day").lower()

        snap = await asyncio.to_thread(trading.get_pretrade_snapshot, sym, False)
        px = limit_price if (order_type == "limit" and limit_price > 0) else snap["price"]
        if px <= 0:
            return {"ok": False, "error": f"Could not determine price for {sym} to enforce notional caps."}, 0.0
        notional = round(qty * px, 2)

        guard_err = mcp_keys.check_trade_guardrails(key_meta, symbol=sym, notional=notional)
        if guard_err:
            return {"ok": False, "blocked": True, "error": guard_err}, 0.0

        verdict = compliance_engine.pre_trade_check(
            symbol=sym, side=side, quantity=qty, est_price=px,
            order_type=order_type, limit_price=limit_price,
            account=snap["account"], positions=snap["positions"],
        )
        if verdict.get("decision") == compliance_engine.BLOCK:
            return {"ok": False, "blocked": True, "error": verdict.get("summary"), "compliance": verdict}, 0.0

        # Atomically reserve cumulative spend before touching the broker.
        key_id = key_meta.get("id")
        if key_id is not None:
            reserved = await mcp_keys.reserve_notional(key_id, notional)
            if not reserved:
                return {"ok": False, "blocked": True, "error": "Insufficient remaining MCP key notional budget."}, 0.0
        else:
            key_meta["spent_notional"] = float(key_meta.get("spent_notional") or 0.0) + notional

        order_res = await asyncio.to_thread(
            trading.place_order,
            symbol=sym,
            quantity=qty,
            side=side,
            order_type=order_type,
            limit_price=limit_price,
            time_in_force=tif,
            price_hint=px,
        )
        if not order_res.get("ok"):
            if key_id is not None:
                await mcp_keys.release_notional(key_id, notional)
            else:
                key_meta["spent_notional"] = max(0.0, float(key_meta.get("spent_notional") or 0.0) - notional)
            return {**order_res, "compliance": verdict}, 0.0
        return {**order_res, "notional": notional, "compliance": verdict}, notional

    return {"ok": False, "error": f"Unhandled tool: {name}"}, 0.0


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 dispatcher
# ---------------------------------------------------------------------------
async def handle_jsonrpc(
    db,
    key_meta: Dict[str, Any],
    payload: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Process one MCP JSON-RPC 2.0 message. Returns None for notifications."""
    msg_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params") or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        scopes = set(key_meta.get("scopes") or [])
        tools = [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
            }
            for t in TOOL_SPECS
            if t["scope"] in scopes
        ]
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": tools}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        tool_args = params.get("arguments") or {}
        if not isinstance(tool_args, dict):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "arguments must be an object"},
            }
        notional = 0.0
        try:
            result, notional = await _execute_tool(db, key_meta, tool_name, tool_args)
            ok = bool(result.get("ok", False))
        except Exception as exc:
            logger.exception("mcp tools/call %s failed", tool_name)
            result = {"ok": False, "error": str(exc)}
            ok = False

        await mcp_keys.log_audit(
            key_id=key_meta.get("id"),
            user_id=key_meta["user_id"],
            tool=tool_name,
            ok=ok,
            notional=notional,
            detail={"args": {k: v for k, v in tool_args.items() if k != "strategy"}},
        )
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(result, default=str)}],
                "isError": not ok,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


# ---------------------------------------------------------------------------
# FastAPI router (Streamable HTTP + key management)
# ---------------------------------------------------------------------------
class CreateMcpKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: List[str] = Field(default_factory=lambda: ["read"])
    max_order_notional: float = Field(default=5000.0, ge=0)
    max_total_notional: float = Field(default=25000.0, ge=0)
    allowed_symbols: List[str] = Field(default_factory=list)
    expires_in_days: int = Field(default=30, ge=1, le=90)


def build_mcp_router(db, get_current_user: Callable[[Request], Any]) -> APIRouter:
    router = APIRouter(prefix="/api/mcp", tags=["mcp"])

    async def _require_user(request: Request) -> str:
        user = await get_current_user(request)
        if user:
            return user["user_id"]
        if os.environ.get("NODE_ENV", "").lower() in ("development", "dev"):
            return "local-copilot"
        raise HTTPException(401, "Authentication required.")

    @router.post("")
    async def mcp_http_endpoint(
        request: Request,
        authorization: str = Header(default=""),
    ):
        """Streamable HTTP MCP endpoint authenticated by a scoped ``mf_mcp_`` bearer key."""
        token = ""
        if authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        key_meta = await mcp_keys.verify_key(token)
        if not key_meta:
            raise HTTPException(401, "Invalid, expired, or revoked MCP API key.")
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(400, f"Invalid JSON-RPC payload: {exc}")
        resp = await handle_jsonrpc(db, key_meta, payload)
        if resp is None:
            return {"ok": True}
        return resp

    @router.post("/keys")
    async def create_mcp_key(payload: CreateMcpKeyRequest, request: Request):
        user_id = await _require_user(request)
        try:
            created = await mcp_keys.create_key(
                user_id=user_id,
                name=payload.name,
                scopes=payload.scopes,
                max_order_notional=payload.max_order_notional,
                max_total_notional=payload.max_total_notional,
                allowed_symbols=payload.allowed_symbols,
                expires_in_days=payload.expires_in_days,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        return created

    @router.get("/keys")
    async def list_mcp_keys(request: Request):
        user_id = await _require_user(request)
        items = await mcp_keys.list_keys(user_id)
        return {"items": items, "count": len(items)}

    @router.delete("/keys/{key_id}")
    async def revoke_mcp_key(key_id: str, request: Request):
        user_id = await _require_user(request)
        ok = await mcp_keys.revoke_key(user_id, key_id)
        if not ok:
            raise HTTPException(404, "MCP key not found.")
        return {"ok": True, "revoked": True, "id": key_id}

    @router.get("/audit")
    async def mcp_audit(request: Request, limit: int = 100):
        user_id = await _require_user(request)
        items = await mcp_keys.list_audit(user_id, limit=limit)
        return {"items": items, "count": len(items)}

    return router


# ---------------------------------------------------------------------------
# Local stdio transport for Claude Code / Cursor / Claude Desktop
# ---------------------------------------------------------------------------
async def _run_stdio() -> None:
    """Line-delimited JSON-RPC 2.0 loop over stdin/stdout."""
    scopes = [s.strip() for s in os.getenv("MARKETFLUX_MCP_SCOPES", "read,propose").split(",") if s.strip()]
    key_meta = {
        "id": None,
        "user_id": os.getenv("MARKETFLUX_MCP_USER_ID", "local-copilot"),
        "scopes": [s for s in scopes if s in mcp_keys.VALID_SCOPES] or ["read"],
        "max_order_notional": float(os.getenv("MARKETFLUX_MCP_MAX_ORDER", "5000")),
        "max_total_notional": float(os.getenv("MARKETFLUX_MCP_MAX_TOTAL", "25000")),
        "spent_notional": 0.0,
        "allowed_symbols": [s.strip().upper() for s in os.getenv("MARKETFLUX_MCP_SYMBOLS", "").split(",") if s.strip()],
    }
    loop = asyncio.get_running_loop()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue
        resp = await handle_jsonrpc(None, key_meta, payload)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, default=str) + "\n")
            sys.stdout.flush()
    _ = loop


if __name__ == "__main__":
    if "--stdio" in sys.argv:
        asyncio.run(_run_stdio())
    else:
        print("Usage: python mcp_server.py --stdio (or use FastAPI route POST /api/mcp)")
