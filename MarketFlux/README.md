# MarketFlux (App Workspace)

See the repository root [README.md](../README.md) for the full architecture, feature overview, MCP setup, and environment guide.

## Quick Commands

```bash
# Backend (:8000) — always use MarketFlux/backend/venv
cd backend
./venv/bin/python -m uvicorn server:app --reload --host 127.0.0.1 --port 8000

# Frontend (:3000) — npm + craco.config.dev.js
cd frontend
BROWSER=none HOST=127.0.0.1 PORT=3000 REACT_APP_BACKEND_URL=http://localhost:8000 npx craco start --config craco.config.dev.js

# Local MCP Server (stdio)
cd backend
MARKETFLUX_MCP_SCOPES=read,propose ./venv/bin/python mcp_server.py --stdio
```

## Backend Subsystems

- `server.py` — FastAPI entrypoint mounting all routers (`api`, `vnext`, `adapter`, `fundos`, `alpaca`, `pilot`, `backtest`, `copilot`, `ledger`, `filings`, `mcp`).
- `conviction_ledger.py` / `ledger_router.py` — Supabase Postgres Conviction Ledger with concurrent SPY-benchmarked nightly grading (`sql/ledger_schema.sql`).
- `compliance_engine.py` — Pure, deterministic pre-trade risk chokepoint (Reg-T, PDT, concentration, wash-sale, notional cap).
- `mcp_server.py` / `mcp_keys.py` — Built-in MCP server (`2025-03-26`, HTTP + stdio) with SHA-256 scoped keys and hard notional/expiry/revocation caps (`sql/mcp_keys_schema.sql`).
- `vnext/alpaca_client.py` / `vnext/alpaca_router.py` — Thread-safe Alpaca clients, TTL price/account/position caches, full broker-mode tenant isolation, TOCTOU-safe sub-account creation.
- `backtest/` — Fast record-array DSL backtest engine, walk-forward, and Monte Carlo runner.
- `evals/` — Golden-query Copilot evaluation harness.
