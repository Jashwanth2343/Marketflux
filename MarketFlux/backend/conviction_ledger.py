"""Conviction Ledger — record every thesis, then grade it against reality.

The ledger is the product spine of MarketFlux: every thesis — whether a
copilot's, an MCP agent's, or a human's — is persisted with its entry signal
score and a STRUCTURED invalidation rule, then auto-graded nightly against SPY.
The output is what free chat tools can't produce: an auditable hit rate and
alpha-per-call.

Storage:
  * **Primary**: Supabase Postgres via the shared asyncpg pool
    (`SUPABASE_DB_URL` > `MARKETFLUX_VNEXT_DATABASE_URL` > `FUNDOS_DATABASE_URL`).
    Schema is applied idempotently from `sql/ledger_schema.sql`.
  * **Optional fallback**: legacy Mongo handle when no Postgres DSN is configured.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from vnext.fundos_pg_client import get_pg_pool, is_pg_configured

logger = logging.getLogger(__name__)

COLLECTION = "ledger_theses"
AUDIT_COLLECTION = "ledger_audit"
CLOSES_COLLECTION = "ledger_daily_closes"

DEFAULT_EXPIRY_DAYS = 90
AUTO_LOG_SCORE_THRESHOLD = float(os.environ.get("LEDGER_AUTOLOG_SCORE", "30"))
_GRADE_FETCH_CONCURRENCY = int(os.environ.get("LEDGER_GRADE_CONCURRENCY", "8"))

VALID_DIRECTIONS = {"long", "short"}
OPEN = "open"
CLOSED = "closed"
INVALIDATED = "invalidated"

_SCHEMA_APPLIED = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _today_iso() -> str:
    return _now().strftime("%Y-%m-%d")


def _parse_date(val: Any) -> Optional[date]:
    if val is None or val == "":
        return None
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    if isinstance(val, datetime):
        return val.date()
    return date.fromisoformat(str(val)[:10])


def _row_to_thesis(row: Any) -> Dict[str, Any]:
    """Normalize an asyncpg Record to the public JSON-safe thesis dict."""
    def _num(v: Any) -> Optional[float]:
        return float(v) if v is not None else None

    def _iso(v: Any) -> Optional[str]:
        if v is None:
            return None
        return v.isoformat()

    return {
        "id": str(row["id"]),
        "user_id": row["user_id"],
        "agent_id": row["agent_id"],
        "ticker": row["ticker"],
        "direction": row["direction"],
        "source": row["source"],
        "status": row["status"],
        "entry_date": str(row["entry_date"]),
        "entry_price": float(row["entry_price"]),
        "composite_score": _num(row["composite_score"]),
        "signal_label": row["signal_label"],
        "rationale": row["rationale"],
        "price_target": _num(row["price_target"]),
        "invalidation_price": _num(row["invalidation_price"]),
        "invalidation_date": str(row["invalidation_date"]) if row["invalidation_date"] else None,
        "invalidation_score_floor": _num(row["invalidation_score_floor"]),
        "invalidation_notes": row["invalidation_notes"] or "",
        "current_price": _num(row["current_price"]),
        "unrealized_return_pct": _num(row["unrealized_return_pct"]),
        "close_date": str(row["close_date"]) if row["close_date"] else None,
        "close_price": _num(row["close_price"]),
        "close_reason": row["close_reason"],
        "return_pct": _num(row["return_pct"]),
        "benchmark_return_pct": _num(row["benchmark_return_pct"]),
        "alpha_pp": _num(row["alpha_pp"]),
        "grade": row["grade"],
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }


async def ensure_schema() -> None:
    """Apply the Conviction Ledger Postgres schema once per process (idempotent)."""
    global _SCHEMA_APPLIED
    if _SCHEMA_APPLIED or not is_pg_configured():
        return
    sql = (Path(__file__).parent / "sql" / "ledger_schema.sql").read_text()
    pool = await get_pg_pool()
    async with pool.acquire() as conn:
        await conn.execute(sql)
    _SCHEMA_APPLIED = True
    logger.info("conviction_ledger: Postgres schema ensured")


# ---------------------------------------------------------------------------
# Pure grading math (unit-tested in tests/test_conviction_ledger.py)
# ---------------------------------------------------------------------------
def thesis_return_pct(entry_price: float, exit_price: float, direction: str) -> float:
    """Direction-adjusted return in percent. Short profits when price falls."""
    if not entry_price:
        return 0.0
    raw = (exit_price / entry_price - 1.0) * 100.0
    return raw if direction == "long" else -raw


def alpha_pp(thesis_ret_pct: float, bench_ret_pct: float, direction: str) -> float:
    """Alpha in percentage points vs SPY over the same window.

    For shorts the benchmark is sign-flipped: a short is judged against
    shorting the market, so falling tape doesn't gift a bad short an A.
    """
    bench = bench_ret_pct if direction == "long" else -bench_ret_pct
    return thesis_ret_pct - bench


def grade_from_alpha(alpha: float) -> str:
    if alpha >= 5.0:
        return "A"
    if alpha >= 1.0:
        return "B"
    if alpha > -1.0:
        return "C"
    if alpha > -5.0:
        return "D"
    return "F"


def evaluate_open_thesis(
    thesis: Dict[str, Any],
    closes: List[Tuple[str, float]],
    as_of: str,
) -> Dict[str, Any]:
    """Decide what happens to one open thesis given its daily closes.

    Pure function: no IO. ``closes`` is a date-ascending list of
    (YYYY-MM-DD, adjusted_close) for the thesis ticker, starting at or after
    entry_date.
    """
    direction = thesis.get("direction", "long")
    target = thesis.get("price_target") or 0.0
    inv_price = thesis.get("invalidation_price") or 0.0
    inv_date = thesis.get("invalidation_date") or ""

    usable = [(d, c) for d, c in closes if d <= as_of and c and c > 0]
    if not usable:
        return {"action": "skip", "why": "no price data"}

    for d, c in usable:
        if target > 0:
            hit = c >= target if direction == "long" else c <= target
            if hit:
                return {"action": "close", "reason": "target", "close_date": d, "close_price": c}
        if inv_price > 0:
            stopped = c <= inv_price if direction == "long" else c >= inv_price
            if stopped:
                return {"action": "close", "reason": "invalidation_price", "close_date": d, "close_price": c}

    if inv_date and as_of >= inv_date:
        on_or_before = [(d, c) for d, c in usable if d <= inv_date] or usable
        d, c = on_or_before[-1]
        return {"action": "close", "reason": "expiry", "close_date": d, "close_price": c}

    return {"action": "update", "current_price": usable[-1][1]}


def window_return_pct(closes: List[Tuple[str, float]], start: str, end: str,
                      entry_price: Optional[float] = None) -> float:
    """Benchmark/raw return in % between the first close >= start and the last
    close <= end. If entry_price is given it anchors the start instead."""
    inside = [(d, c) for d, c in closes if start <= d <= end and c and c > 0]
    if not inside:
        return 0.0
    first = entry_price if entry_price else inside[0][1]
    last = inside[-1][1]
    if not first:
        return 0.0
    return (last / first - 1.0) * 100.0


# ---------------------------------------------------------------------------
# Price data — daily adjusted closes, cached on disk (24h) by backtest.data
# and mirrored into Postgres (or legacy Mongo) for an auditable grading record.
# ---------------------------------------------------------------------------
async def _fetch_closes(symbol: str, start: str, end: str) -> List[Tuple[str, float]]:
    from backtest.data import load_ohlcv

    def _load() -> List[Tuple[str, float]]:
        df = load_ohlcv(symbol, start=start, end=end, interval="1d")
        if df is None or df.empty or "close" not in df.columns:
            return []
        return [(idx.strftime("%Y-%m-%d"), float(v)) for idx, v in df["close"].items()]

    try:
        return await asyncio.to_thread(_load)
    except Exception as exc:  # noqa: BLE001
        logger.warning("ledger: close fetch failed for %s: %s", symbol, exc)
        return []


async def _mirror_closes(db, symbol: str, closes: List[Tuple[str, float]]) -> None:
    if not closes:
        return
    recent = closes[-120:]
    if is_pg_configured():
        try:
            await ensure_schema()
            pool = await get_pg_pool()
            rows = [(symbol, _parse_date(d), round(float(c), 4)) for d, c in recent]
            async with pool.acquire() as conn:
                await conn.executemany(
                    """INSERT INTO ledger_daily_closes (symbol, date, close)
                       VALUES ($1, $2, $3)
                       ON CONFLICT (symbol, date) DO UPDATE SET close = EXCLUDED.close""",
                    rows,
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("ledger: pg close mirror skipped: %s", exc)
        return
    if db is None:
        return
    try:
        from pymongo import UpdateOne
        ops = [UpdateOne({"symbol": symbol, "date": d},
                         {"$set": {"close": c}}, upsert=True) for d, c in recent]
        await db[CLOSES_COLLECTION].bulk_write(ops, ordered=False)
    except Exception as exc:  # noqa: BLE001
        logger.debug("ledger: close mirror skipped: %s", exc)


# ---------------------------------------------------------------------------
# Audit trail — append-only; every mutation lands here
# ---------------------------------------------------------------------------
async def _audit(db, thesis_id: str, event: str, detail: Dict[str, Any]) -> None:
    if is_pg_configured():
        try:
            await ensure_schema()
            pool = await get_pg_pool()
            async with pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO ledger_audit (thesis_id, event, detail)
                       VALUES ($1::uuid, $2, $3::jsonb)""",
                    thesis_id, event, json.dumps(detail or {}, default=str),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("ledger: pg audit write failed: %s", exc)
        return
    if db is None:
        return
    try:
        await db[AUDIT_COLLECTION].insert_one({
            "thesis_id": thesis_id,
            "event": event,
            "detail": detail,
            "at": _now().isoformat(),
        })
    except Exception as exc:  # noqa: BLE001
        logger.warning("ledger: audit write failed: %s", exc)


async def get_audit(db, user_id: str, thesis_id: str) -> Optional[List[Dict[str, Any]]]:
    """Return append-only audit rows for a thesis owned by user_id, or None if not found."""
    if is_pg_configured():
        await ensure_schema()
        pool = await get_pg_pool()
        try:
            uuid.UUID(thesis_id)
        except ValueError:
            return None
        async with pool.acquire() as conn:
            owner = await conn.fetchval(
                "SELECT 1 FROM ledger_theses WHERE id = $1::uuid AND user_id = $2",
                thesis_id, user_id,
            )
            if not owner:
                return None
            rows = await conn.fetch(
                """SELECT thesis_id, event, detail, at FROM ledger_audit
                   WHERE thesis_id = $1::uuid ORDER BY at ASC LIMIT 200""",
                thesis_id,
            )
        out: List[Dict[str, Any]] = []
        for r in rows:
            detail = r["detail"]
            if isinstance(detail, str):
                try:
                    detail = json.loads(detail)
                except json.JSONDecodeError:
                    pass
            out.append({
                "thesis_id": str(r["thesis_id"]),
                "event": r["event"],
                "detail": detail or {},
                "at": r["at"].isoformat() if r["at"] else None,
            })
        return out

    if db is None:
        return None
    t = await db[COLLECTION].find_one({"id": thesis_id, "user_id": user_id})
    if not t:
        return None
    return await db[AUDIT_COLLECTION].find(
        {"thesis_id": thesis_id}, {"_id": 0}
    ).sort("at", 1).to_list(200)


def _public(doc: Dict[str, Any]) -> Dict[str, Any]:
    doc.pop("_id", None)
    return doc


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------
async def create_thesis(
    db,
    *,
    user_id: str,
    agent_id: str,
    ticker: str,
    direction: str,
    rationale: str,
    source: str = "manual",
    entry_price: Optional[float] = None,
    composite_score: Optional[float] = None,
    signal_label: Optional[str] = None,
    price_target: Optional[float] = None,
    invalidation_price: Optional[float] = None,
    invalidation_date: Optional[str] = None,
    invalidation_score_floor: Optional[float] = None,
    invalidation_notes: str = "",
) -> Dict[str, Any]:
    ticker = (ticker or "").strip().upper()
    direction = (direction or "long").strip().lower()
    if not ticker:
        return {"ok": False, "error": "ticker is required"}
    if direction not in VALID_DIRECTIONS:
        return {"ok": False, "error": "direction must be 'long' or 'short'"}
    if not (rationale or "").strip():
        return {"ok": False, "error": "rationale is required"}

    entry_date = _today_iso()
    if not entry_price or entry_price <= 0:
        # Fast path: use cached Alpaca snapshot / price before falling back to OHLCV.
        try:
            from vnext.alpaca_client import get_latest_price
            live = await asyncio.to_thread(get_latest_price, ticker)
            if live and live > 0:
                entry_price = live
        except Exception:
            pass
    if not entry_price or entry_price <= 0:
        lookback = (_now() - timedelta(days=7)).strftime("%Y-%m-%d")
        closes = await _fetch_closes(ticker, lookback, entry_date)
        if not closes:
            return {"ok": False, "error": f"could not fetch an entry price for {ticker}"}
        entry_price = closes[-1][1]

    if not invalidation_date:
        invalidation_date = (_now() + timedelta(days=DEFAULT_EXPIRY_DAYS)).strftime("%Y-%m-%d")

    now = _now()
    doc = {
        "id": str(uuid.uuid4()),
        "user_id": user_id,
        "agent_id": (agent_id or "human").strip()[:64],
        "ticker": ticker,
        "direction": direction,
        "source": source,
        "status": OPEN,
        "entry_date": entry_date,
        "entry_price": round(float(entry_price), 4),
        "composite_score": composite_score,
        "signal_label": signal_label,
        "rationale": (rationale or "").strip()[:8000],
        "price_target": float(price_target) if price_target else None,
        "invalidation_price": float(invalidation_price) if invalidation_price else None,
        "invalidation_date": invalidation_date,
        "invalidation_score_floor": float(invalidation_score_floor) if invalidation_score_floor else None,
        "invalidation_notes": (invalidation_notes or "").strip()[:1000],
        "current_price": round(float(entry_price), 4),
        "unrealized_return_pct": 0.0,
        "close_date": None,
        "close_price": None,
        "close_reason": None,
        "return_pct": None,
        "benchmark_return_pct": None,
        "alpha_pp": None,
        "grade": None,
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }

    if is_pg_configured():
        await ensure_schema()
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """INSERT INTO ledger_theses (
                       id, user_id, agent_id, ticker, direction, source, status,
                       entry_date, entry_price, composite_score, signal_label,
                       rationale, price_target, invalidation_price, invalidation_date,
                       invalidation_score_floor, invalidation_notes,
                       current_price, unrealized_return_pct, created_at, updated_at
                   ) VALUES (
                       $1::uuid, $2, $3, $4, $5, $6, $7,
                       $8, $9, $10, $11,
                       $12, $13, $14, $15,
                       $16, $17,
                       $18, $19, $20, $21
                   ) RETURNING *""",
                doc["id"], doc["user_id"], doc["agent_id"], doc["ticker"], doc["direction"],
                doc["source"], doc["status"], _parse_date(entry_date), doc["entry_price"],
                doc["composite_score"], doc["signal_label"], doc["rationale"],
                doc["price_target"], doc["invalidation_price"], _parse_date(invalidation_date),
                doc["invalidation_score_floor"], doc["invalidation_notes"],
                doc["current_price"], doc["unrealized_return_pct"], now, now,
            )
        item = _row_to_thesis(row)
        await _audit(db, item["id"], "created", {"source": source, "agent_id": item["agent_id"],
                                                 "ticker": ticker, "entry_price": item["entry_price"]})
        return {"ok": True, "item": item}

    await db[COLLECTION].insert_one(dict(doc))
    await _audit(db, doc["id"], "created", {"source": source, "agent_id": doc["agent_id"],
                                            "ticker": ticker, "entry_price": doc["entry_price"]})
    return {"ok": True, "item": _public(doc)}


async def list_theses(db, user_id: str, status: Optional[str] = None,
                      agent_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
    limit = min(max(int(limit), 1), 500)
    if is_pg_configured():
        await ensure_schema()
        pool = await get_pg_pool()
        clauses = ["user_id = $1"]
        params: List[Any] = [user_id]
        if status:
            params.append(status)
            clauses.append(f"status = ${len(params)}")
        if agent_id:
            params.append(agent_id)
            clauses.append(f"agent_id = ${len(params)}")
        params.append(limit)
        sql = (
            f"SELECT * FROM ledger_theses WHERE {' AND '.join(clauses)} "
            f"ORDER BY created_at DESC LIMIT ${len(params)}"
        )
        async with pool.acquire() as conn:
            rows = await conn.fetch(sql, *params)
        return [_row_to_thesis(r) for r in rows]

    q: Dict[str, Any] = {"user_id": user_id}
    if status:
        q["status"] = status
    if agent_id:
        q["agent_id"] = agent_id
    cur = db[COLLECTION].find(q, {"_id": 0}).sort("created_at", -1).limit(limit)
    return [doc async for doc in cur]


def _compute_stats(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    open_rows = [r for r in rows if r.get("status") == OPEN]
    graded = [r for r in rows if r.get("grade")]
    decisive = [r for r in graded if r["grade"] != "C"]
    wins = [r for r in decisive if r["grade"] in ("A", "B")]
    alphas = [r["alpha_pp"] for r in graded if isinstance(r.get("alpha_pp"), (int, float))]

    per_agent: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        a = per_agent.setdefault(r.get("agent_id") or "human",
                                 {"total": 0, "open": 0, "graded": 0, "wins": 0, "alpha_sum": 0.0})
        a["total"] += 1
        if r.get("status") == OPEN:
            a["open"] += 1
        if r.get("grade"):
            a["graded"] += 1
            if r["grade"] in ("A", "B"):
                a["wins"] += 1
            if isinstance(r.get("alpha_pp"), (int, float)):
                a["alpha_sum"] += r["alpha_pp"]

    return {
        "total": len(rows),
        "open": len(open_rows),
        "graded": len(graded),
        "hit_rate_pct": round(len(wins) / len(decisive) * 100, 1) if decisive else None,
        "avg_alpha_pp": round(sum(alphas) / len(alphas), 2) if alphas else None,
        "grade_counts": {g: sum(1 for r in graded if r["grade"] == g) for g in "ABCDF"},
        "per_agent": per_agent,
    }


async def get_stats(db, user_id: str) -> Dict[str, Any]:
    """Hit rate, average alpha per call, and per-agent breakdown."""
    if is_pg_configured():
        await ensure_schema()
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM ledger_theses WHERE user_id = $1 ORDER BY created_at DESC LIMIT 2000",
                user_id,
            )
        return _compute_stats([_row_to_thesis(r) for r in rows])

    rows = await db[COLLECTION].find({"user_id": user_id}, {"_id": 0}).to_list(2000)
    return _compute_stats(rows)


async def close_thesis(db, user_id: str, thesis_id: str, reason: str = "manual") -> Dict[str, Any]:
    """Manually close an open thesis at the latest close and grade it."""
    if is_pg_configured():
        await ensure_schema()
        try:
            uuid.UUID(thesis_id)
        except ValueError:
            return {"ok": False, "error": "thesis not found"}
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM ledger_theses WHERE id = $1::uuid AND user_id = $2",
                thesis_id, user_id,
            )
        t = _row_to_thesis(row) if row else None
    else:
        t = await db[COLLECTION].find_one({"id": thesis_id, "user_id": user_id}, {"_id": 0})

    if not t:
        return {"ok": False, "error": "thesis not found"}
    if t.get("status") != OPEN:
        return {"ok": False, "error": "thesis is not open"}

    today = _today_iso()
    closes = await _fetch_closes(t["ticker"], t["entry_date"], today)
    if not closes:
        return {"ok": False, "error": f"no price data for {t['ticker']}"}
    close_date, close_price = closes[-1]
    return await _settle(db, t, close_date, close_price, reason)


async def _settle(
    db,
    thesis: Dict[str, Any],
    close_date: str,
    close_price: float,
    reason: str,
    spy_closes: Optional[List[Tuple[str, float]]] = None,
) -> Dict[str, Any]:
    """Compute final return/alpha/grade and persist the closed thesis."""
    bench = spy_closes if spy_closes is not None else await _fetch_closes("SPY", thesis["entry_date"], close_date)
    t_ret = thesis_return_pct(thesis["entry_price"], close_price, thesis["direction"])
    b_ret = window_return_pct(bench, thesis["entry_date"], close_date)
    a_pp = alpha_pp(t_ret, b_ret, thesis["direction"])
    grade = grade_from_alpha(a_pp)
    status = INVALIDATED if reason in ("invalidation_price", "score_floor") else CLOSED

    now = _now()
    fields = {
        "status": status,
        "close_date": close_date,
        "close_price": round(float(close_price), 4),
        "close_reason": reason,
        "return_pct": round(t_ret, 2),
        "benchmark_return_pct": round(b_ret, 2),
        "alpha_pp": round(a_pp, 2),
        "grade": grade,
        "updated_at": now.isoformat(),
    }

    if is_pg_configured():
        await ensure_schema()
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """UPDATE ledger_theses
                   SET status = $2, close_date = $3, close_price = $4,
                       close_reason = $5, return_pct = $6,
                       benchmark_return_pct = $7, alpha_pp = $8,
                       grade = $9, updated_at = $10
                   WHERE id = $1::uuid""",
                thesis["id"], status, _parse_date(close_date), fields["close_price"],
                reason, fields["return_pct"], fields["benchmark_return_pct"],
                fields["alpha_pp"], grade, now,
            )
    else:
        await db[COLLECTION].update_one({"id": thesis["id"]}, {"$set": fields})

    await _audit(db, thesis["id"], "graded", {"reason": reason, **fields})
    return {"ok": True, "item": {**thesis, **fields}}


# ---------------------------------------------------------------------------
# Nightly grading job — concurrent ticker fetches + single SPY fetch
# ---------------------------------------------------------------------------
async def grade_all(db, as_of: Optional[str] = None) -> Dict[str, Any]:
    """Evaluate every open thesis across all users. Idempotent and concurrent."""
    as_of = as_of or _today_iso()
    if is_pg_configured():
        await ensure_schema()
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM ledger_theses WHERE status = $1 LIMIT 5000", OPEN,
            )
        open_rows = [_row_to_thesis(r) for r in rows]
    else:
        open_rows = await db[COLLECTION].find({"status": OPEN}, {"_id": 0}).to_list(2000)

    if not open_rows:
        return {"ok": True, "open": 0, "closed": 0, "updated": 0, "skipped": 0}

    by_ticker: Dict[str, List[Dict[str, Any]]] = {}
    for r in open_rows:
        by_ticker.setdefault(r["ticker"], []).append(r)

    global_earliest = min(t["entry_date"] for t in open_rows)
    sem = asyncio.Semaphore(max(1, _GRADE_FETCH_CONCURRENCY))

    async def _bounded_fetch(sym: str, start: str) -> Tuple[str, List[Tuple[str, float]]]:
        async with sem:
            return sym, await _fetch_closes(sym, start, as_of)

    # Fetch SPY benchmark ONCE alongside all open tickers concurrently.
    tasks = [_bounded_fetch("SPY", global_earliest)]
    for ticker, theses in by_ticker.items():
        if ticker != "SPY":
            tasks.append(_bounded_fetch(ticker, min(t["entry_date"] for t in theses)))
    results = await asyncio.gather(*tasks)
    closes_by_symbol: Dict[str, List[Tuple[str, float]]] = dict(results)
    spy_closes = closes_by_symbol.get("SPY", [])

    closed = updated = skipped = 0
    for ticker, theses in by_ticker.items():
        closes = closes_by_symbol.get(ticker, [])
        await _mirror_closes(db, ticker, closes)
        if not closes:
            skipped += len(theses)
            continue
        for t in theses:
            t_closes = [(d, c) for d, c in closes if d >= t["entry_date"]]
            decision = evaluate_open_thesis(t, t_closes, as_of)
            if decision["action"] == "close":
                await _settle(
                    db, t, decision["close_date"], decision["close_price"],
                    decision["reason"], spy_closes=spy_closes,
                )
                closed += 1
            elif decision["action"] == "update":
                cur = round(decision["current_price"], 4)
                unr = round(thesis_return_pct(t["entry_price"], cur, t["direction"]), 2)
                now = _now()
                if is_pg_configured():
                    pool = await get_pg_pool()
                    async with pool.acquire() as conn:
                        await conn.execute(
                            """UPDATE ledger_theses
                               SET current_price = $2, unrealized_return_pct = $3, updated_at = $4
                               WHERE id = $1::uuid""",
                            t["id"], cur, unr, now,
                        )
                else:
                    await db[COLLECTION].update_one({"id": t["id"]}, {"$set": {
                        "current_price": cur,
                        "unrealized_return_pct": unr,
                        "updated_at": now.isoformat(),
                    }})
                updated += 1
            else:
                skipped += 1

    summary = {"ok": True, "as_of": as_of, "open": len(open_rows),
               "closed": closed, "updated": updated, "skipped": skipped}
    logger.info("ledger grade_all: %s", summary)
    return summary


# ---------------------------------------------------------------------------
# Auto-log — called by the copilot at end of turn (see copilot_agent._finalize)
# ---------------------------------------------------------------------------
async def auto_log_from_turn(db, user_id: str, turn_events: List[Dict[str, Any]],
                             final_text: str, agent_id: str = "copilot") -> int:
    """Apply the capture rule to one conversation turn."""
    if (not is_pg_configured() and db is None) or not turn_events:
        return 0

    scores: Dict[str, Dict[str, Any]] = {}
    sized: Dict[str, Dict[str, Any]] = {}
    for ev in turn_events:
        kind = ev.get("kind") or ev.get("type")
        sym = (ev.get("symbol") or ev.get("ticker") or "").upper()
        if not sym:
            continue
        if kind == "signals" and isinstance(ev.get("composite_score"), (int, float)):
            scores[sym] = ev
        elif kind == "stock_risk" and ev.get("sizing_recommendation"):
            sized.setdefault(sym, ev)
        elif kind == "trade" and ev.get("side"):
            sized[sym] = ev

    logged = 0
    for sym, sig in scores.items():
        score = float(sig["composite_score"])
        if abs(score) < AUTO_LOG_SCORE_THRESHOLD or sym not in sized:
            continue
        if is_pg_configured():
            await ensure_schema()
            pool = await get_pg_pool()
            async with pool.acquire() as conn:
                existing = await conn.fetchval(
                    """SELECT 1 FROM ledger_theses
                       WHERE user_id = $1 AND agent_id = $2 AND ticker = $3 AND status = $4
                       LIMIT 1""",
                    user_id, agent_id, sym, OPEN,
                )
        else:
            existing = await db[COLLECTION].find_one(
                {"user_id": user_id, "agent_id": agent_id, "ticker": sym, "status": OPEN})
        if existing:
            continue
        direction = "long" if score > 0 else "short"
        trade_ev = sized[sym]
        entry_price = None
        if trade_ev.get("price"):
            try:
                entry_price = float(trade_ev["price"])
            except (TypeError, ValueError):
                entry_price = None
        res = await create_thesis(
            db, user_id=user_id, agent_id=agent_id, ticker=sym, direction=direction,
            rationale=(final_text or "").strip()[:8000] or f"Auto-logged from copilot turn ({sig.get('signal_label')})",
            source="copilot-auto", entry_price=entry_price,
            composite_score=score, signal_label=sig.get("signal_label"),
        )
        if res.get("ok"):
            logged += 1
            logger.info("ledger auto-logged %s %s (score %.1f) for %s", direction, sym, score, user_id)
    return logged
