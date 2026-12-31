"""Unit tests for the upgraded trading engine, cache layer, broker isolation,
approval-time compliance re-check, and accelerated backtest engine."""
import asyncio
import os
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import copilot_trades  # noqa: E402
import copilot_trading_tools as trading  # noqa: E402
from backtest.dsl import Strategy, validate_strategy  # noqa: E402
from backtest.engine import run_engine  # noqa: E402
from vnext import alpaca_client  # noqa: E402


# ---------------------------------------------------------------------------
# Alpaca client caching & invalidation
# ---------------------------------------------------------------------------
def test_price_and_account_cache_hit_and_invalidate():
    alpaca_client.clear_all_caches()
    calls = {"acct": 0, "pos": 0}

    def fake_acct():
        calls["acct"] += 1
        return {"equity": "100000", "buying_power": "100000", "cash": "100000"}

    def fake_pos():
        calls["pos"] += 1
        return [{"symbol": "NVDA", "qty": "10", "current_price": "135.50", "market_value": "1355"}]

    with patch.object(alpaca_client, "get_account", side_effect=fake_acct), \
         patch.object(alpaca_client, "get_positions", side_effect=fake_pos):
        assert alpaca_client.get_account_cached(ttl=5.0)["equity"] == "100000"
        assert alpaca_client.get_account_cached(ttl=5.0)["equity"] == "100000"
        assert calls["acct"] == 1

        # Warm positions cache should serve get_latest_price with zero extra calls.
        assert alpaca_client.get_positions_cached(ttl=5.0)[0]["symbol"] == "NVDA"
        assert alpaca_client.get_latest_price("NVDA", ttl=5.0, use_yfinance_fallback=False) == 135.50
        assert calls["pos"] == 1

        alpaca_client.invalidate_account_cache()
        assert alpaca_client.get_account_cached(ttl=5.0)["equity"] == "100000"
        assert calls["acct"] == 2
    alpaca_client.clear_all_caches()


def test_pretrade_snapshot_runs_concurrently():
    alpaca_client.clear_all_caches()

    def slow_acct():
        time.sleep(0.08)
        return {"equity": "100000", "buying_power": "100000"}

    def slow_pos():
        time.sleep(0.08)
        return []

    def slow_px(_sym):
        time.sleep(0.08)
        return 100.0

    with patch.object(alpaca_client, "get_account", side_effect=slow_acct), \
         patch.object(alpaca_client, "get_positions", side_effect=slow_pos), \
         patch.object(alpaca_client, "get_latest_price", side_effect=slow_px):
        t0 = time.perf_counter()
        snap = trading.get_pretrade_snapshot("AAPL", use_cache=False)
        elapsed = time.perf_counter() - t0

    assert snap["price"] == 100.0
    assert snap["account"]["equity"] == "100000"
    # Serial would be ~0.24s; concurrent should stay well below 0.20s.
    assert elapsed < 0.20
    alpaca_client.clear_all_caches()


# ---------------------------------------------------------------------------
# Broker-mode isolation helpers
# ---------------------------------------------------------------------------
def test_broker_isolation_helpers_scope_to_account():
    fake_order = SimpleNamespace(
        id="ord-1", symbol="AAPL", qty=1, filled_qty=1, side="buy",
        type="market", time_in_force="day", status="filled",
        limit_price=None, stop_price=None, filled_avg_price=190.0,
        created_at=None, updated_at=None, submitted_at=None, filled_at=None,
    )
    mock_client = MagicMock()
    mock_client.get_order_for_account_by_id.return_value = fake_order
    mock_client.cancel_orders_for_account.return_value = [SimpleNamespace(id="c1", status="canceled")]
    mock_client.close_all_positions_for_account.return_value = [fake_order]

    with patch.object(alpaca_client, "_get_broker_client", return_value=mock_client):
        got = alpaca_client.broker_get_order("acct-abc", "ord-1")
        assert got["order_id"] == "ord-1"
        mock_client.get_order_for_account_by_id.assert_called_once_with(
            account_id="acct-abc", order_id="ord-1"
        )

        cancelled = alpaca_client.broker_cancel_all_orders("acct-abc")
        assert cancelled == [{"id": "c1", "status": "canceled"}]
        mock_client.cancel_orders_for_account.assert_called_once_with(account_id="acct-abc")

        closed = alpaca_client.broker_close_all_positions("acct-abc")
        assert len(closed) == 1
        mock_client.close_all_positions_for_account.assert_called_once_with(
            account_id="acct-abc", cancel_orders=True
        )


# ---------------------------------------------------------------------------
# Approval-time compliance re-check (FR4)
# ---------------------------------------------------------------------------
def test_execute_pending_blocks_when_compliance_fails_at_approval():
    pending_doc = {
        "id": "11111111-1111-1111-1111-111111111111",
        "tool": "place_order",
        "args": {"symbol": "NVDA", "side": "buy", "quantity": 1000, "order_type": "market"},
        "preview": {},
    }
    recorded = {}

    async def fake_claim(db, user_id, pid, cutoff):
        return pending_doc

    async def fake_set_result(db, pid, status, result):
        recorded["status"] = status
        recorded["result"] = result

    async def run():
        with patch("copilot_store.claim_pending", side_effect=fake_claim), \
             patch("copilot_store.set_pending_result", side_effect=fake_set_result), \
             patch.object(trading, "get_pretrade_snapshot", return_value={
                 "account": {"equity": "50000", "buying_power": "10000"},
                 "positions": [],
                 "price": 150.0,
             }), \
             patch.object(trading, "place_order") as mock_place:
            res = await copilot_trades.execute_pending(None, "u1", pending_doc["id"])
            mock_place.assert_not_called()
            return res

    res = asyncio.run(run())
    assert res["ok"] is False
    assert res["blocked"] is True
    assert recorded["status"] == "failed"


# ---------------------------------------------------------------------------
# Accelerated backtest engine sanity + speed
# ---------------------------------------------------------------------------
def test_fast_backtest_engine_handles_multi_symbol_universe():
    rng = np.random.default_rng(42)
    dates = pd.bdate_range("2022-01-03", periods=500)
    data = {}
    universe = [f"SYM{i}" for i in range(10)]
    for sym in universe:
        rets = rng.normal(0.0005, 0.015, size=len(dates))
        close = 100.0 * np.cumprod(1.0 + rets)
        data[sym] = pd.DataFrame({
            "open": close * (1.0 - 0.001),
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": 1_000_000.0,
        }, index=dates)

    spec = {
        "name": "fast-sma-cross",
        "universe": universe,
        "indicators": {
            "fast": {"type": "sma", "period": 10},
            "slow": {"type": "sma", "period": 30},
        },
        "entry": {"crosses_above": ["fast", "slow"]},
        "exit": {"crosses_below": ["fast", "slow"]},
        "position_sizing": {"type": "equal_weight"},
        "max_positions": 5,
    }
    validate_strategy(spec)
    strat = Strategy.from_dict(spec)

    t0 = time.perf_counter()
    res = run_engine(strat, data, initial_capital=100_000.0)
    elapsed = time.perf_counter() - t0

    assert len(res.equity_curve) == len(dates)
    assert res.final_equity > 0
    assert len(res.trades) > 0
    # 500 bars x 10 symbols should run comfortably sub-second.
    assert elapsed < 1.0
