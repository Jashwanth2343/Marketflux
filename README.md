# MarketFlux

**The glass-box AI-native quant research terminal.**

MarketFlux connects live market intelligence, SEC EDGAR filings, structured investment theses, multi-agent debate, bar-by-bar backtesting, deterministic pre-trade compliance, approval-gated Alpaca paper execution, and an auto-graded **Conviction Ledger** into one traceable workflow — plus a scoped **MCP Server** so Claude, ChatGPT, Cursor, and Claude Code can plug directly into your research desk.

> Paper trading & research software only — not investment advice. No real-money custody path.

---

## Core Workflow

```text
Research / Command Terminal (/intelligence)
    -> SEC EDGAR + Proprietary Quant Signals + Macro Regime
    -> Structured Thesis with Invalidation Rules (/intelligence/thesis/*)
    -> DSL Backtest Lab: walk-forward + Monte Carlo (/backtest)
    -> 5-Agent Strategy Swarm Debate (/copilot)
    -> Deterministic Compliance Engine (Reg-T, PDT, Concentration, Wash-Sale)
    -> Explicit Human Approval Gate -> Alpaca Paper Execution
    -> Conviction Ledger auto-graded A-F vs. SPY (/ledger)
```

---

## Key Capabilities

- **Intelligence Hub Command Terminal (`/intelligence`)** — Hybrid Bloomberg-style function codes (`RES`, `N`, `SCR`, `MAC`, `TH`) and natural-language routing in one command bar, with live security header, sparkline, composite quant signal chip, persistent monitor list, and grounded cited AI tape-reads.
- **Trading Copilot (`/copilot`)** — Streaming SSE assistant with 35 tools, parallel read-tool fan-out, persistent approval queue, approval-time compliance re-check, layered semantic memory (Mem0 + pgvector), and standing agents.
- **Deterministic Pre-Trade Compliance (`compliance_engine.py`)** — Pure, zero-I/O institutional chokepoint enforcing Reg-T buying power, FINRA PDT equity floor, single-name concentration caps, penny-stock liquidity, wash-sale awareness, and per-order notional ceilings. `BLOCK` verdicts halt execution even in autonomous mode.
- **Conviction Ledger (`/ledger`)** — Every manual, copilot, or MCP thesis is persisted to **Supabase Postgres** with structured invalidation rules and auto-graded nightly concurrently against SPY (`A >= +5pp` through `F <= -5pp`), with an append-only audit trail.
- **Accelerated Execution & Backtest Engine** — Thread-safe Alpaca clients with in-process TTL price/account/position caches (invalidated on writes), concurrent pre-trade snapshot fetching, full broker-mode tenant isolation (TOCTOU-safe sub-account creation), and a fast record-array bar-by-bar DSL backtester.
- **MarketFlux MCP Server (`marketflux-mcp`)** — Zero-dependency JSON-RPC 2.0 MCP server (`POST /api/mcp` and `--stdio`) with SHA-256 hashed scoped API keys (`read`, `propose`, `paper_trade`), per-order notional caps, atomic cumulative budgets, symbol allowlists, mandatory 1–90 day expiry, and instant kill switch.
- **Pilots & Leaderboard (`/leaderboard`)** — Configurable AI portfolio managers with mandates, risk policies, drift badges, journals, kill switches, and adversarial debates.
- **EDGAR Filings Terminal** — Direct SEC filings lookup, 10-K risk-factor diffs, and full-text search.

---

## Architecture

```mermaid
graph TD
    U[Operator / Browser] -->|HTTP + SSE| FE[React CRA + CRACO - :3000]
    AI[Claude / ChatGPT / Cursor / Claude Code] -->|MCP JSON-RPC 2.0 + Scoped Bearer Key| MCP[/api/mcp]
    FE -->|Auth| SA[Supabase Auth]
    FE -->|API| BE[FastAPI Backend - :8000]
    MCP --> BE
    BE -->|asyncpg Pool / pgvector| PG[(Supabase Postgres)]
    BE -->|TTL Cache + Concurrent Snapshots| ALP[Alpaca Paper / Broker API]
    BE --> CE[Deterministic Compliance Engine]
    BE --> BT[Backtest Lab + Conviction Ledger]
    BE --> LLM[Gemini / OpenRouter / NVIDIA]
    BE --> MKT[SEC EDGAR / Market Data / RSS]
```

---

## Tech Stack

| Layer | Technologies |
| :--- | :--- |
| Frontend | React 19, CRACO, Tailwind CSS, Radix/shadcn UI, Recharts, npm |
| Backend | FastAPI, Python 3.10+, uvicorn (`uvloop`, `httptools`), `orjson`, `asyncpg` |
| Data & Auth | Supabase Auth, Supabase Postgres, `pgvector` (optional legacy Mongo fallback) |
| Execution | Alpaca Trading API (paper) & Broker API (multi-tenant isolated sandbox) |
| AI & Memory | Google Gemini, optional OpenRouter / NVIDIA NIM, Mem0 over pgvector |
| Agent Protocol | Built-in MCP Server (`2025-03-26`, HTTP + stdio) with scoped API keys |

---

![MarketFlux](assets/hero.png)

Backend runs on port **8000** using `MarketFlux/backend/venv` (canonical venv):

```bash
cd MarketFlux/backend
./venv/bin/python -m uvicorn server:app --reload --host 127.0.0.1 --port 8000
```

Frontend runs on port **3000** using `npm` and `craco.config.dev.js`:

```bash
cd MarketFlux/frontend
cp .env.example .env.local
yarn install
BROWSER=none HOST=127.0.0.1 PORT=3000 \
  REACT_APP_BACKEND_URL=http://localhost:8000 \
  yarn start
```

Open `http://localhost:3000`.

### Connecting Claude / Cursor / Claude Code via MCP

**Local stdio mode:**

```bash
cd MarketFlux/backend
MARKETFLUX_MCP_SCOPES=read,propose ./venv/bin/python mcp_server.py --stdio
```

**Remote HTTP mode:**

1. Mint a scoped key via `POST /api/mcp/keys` (returns `mf_mcp_...` once; only its SHA-256 hash is stored).
2. Point your MCP client to `http://localhost:8000/api/mcp` with header `Authorization: Bearer mf_mcp_<token>`.
3. Revoke instantly anytime via `DELETE /api/mcp/keys/{id}` and inspect calls via `GET /api/mcp/audit`.

Available MCP tools: `mf_market_clock`, `mf_get_price`, `mf_get_account`, `mf_get_positions`, `mf_edgar_filings`, `mf_compliance_precheck`, `mf_run_backtest`, `mf_get_ledger_stats`, `mf_list_theses`, `mf_log_thesis`, `mf_propose_paper_trade`, `mf_execute_paper_trade`.

---

## Environment Variables

**Frontend (`MarketFlux/frontend/.env`):**

```env
REACT_APP_BACKEND_URL=http://localhost:8000
REACT_APP_SUPABASE_URL=https://your-project.supabase.co
REACT_APP_SUPABASE_ANON_KEY=your-anon-key
```

**Backend (`MarketFlux/backend/.env`):**

```env
ALLOWED_ORIGINS=http://localhost:3000
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_ANON_KEY=your-anon-key
SUPABASE_SERVICE_KEY=your-service-role-key
SUPABASE_DB_URL=postgresql://...
GEMINI_API_KEY=your-gemini-key
APCA_API_KEY_ID=your-paper-api-key-id
APCA_API_SECRET_KEY=your-paper-api-secret-key
# Optional: OPENROUTER_API_KEY, NVIDIA_NIM_API_KEY, LEDGER_GRADE_TOKEN, ALPACA_MODE=broker
```

---

## Tests & Verification

```bash
# Backend unit tests
cd MarketFlux/backend
./venv/bin/python -m pytest tests/ -v

# Frontend tests & production build
cd MarketFlux/frontend
CI=true npx craco test --watchAll=false --passWithNoTests
CI=true npx craco build --config craco.config.dev.js
```

### Postgres Schemas (auto-applied idempotently)

- `MarketFlux/backend/sql/copilot_core_schema.sql` — Pending trades, chat history, trade log
- `MarketFlux/backend/sql/ledger_schema.sql` — Conviction Ledger theses, append-only audit, daily closes
- `MarketFlux/backend/sql/mcp_keys_schema.sql` — Scoped MCP API keys & audit log
- `MarketFlux/backend/sql/vnext_pgvector_schema.sql` — Theses, policies, pilots, pgvector memory
