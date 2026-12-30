"""Bar-by-bar portfolio simulator.

Design principles
-----------------
* Signals are evaluated on bar ``t`` close. Fills happen at bar ``t+1`` open
  with slippage applied — this prevents lookahead bias. The final bar therefore
  cannot open a new position; open positions are force-closed at the last close.
* Exit logic is checked before entry logic each bar, so a stop-out frees capital
  for new entries the same day.
* Position sizing uses the current equity (cash + marked-to-market positions) so
  the strategy compounds.
* The simulator is symbol-independent for indicator computation but
  portfolio-aware for sizing and the ``max_positions`` cap.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional

import pandas as pd

from .costs import CostModel, DEFAULT_COSTS
from .dsl import Strategy, TradeState, evaluate
from .indicators import attach_indicators


@dataclass
class Position:
    symbol: str
    shares: float
    entry_price: float       # post-slippage
    entry_date: pd.Timestamp
    entry_bar_index: int
    cost_basis: float        # shares * entry_price + commission paid


@dataclass
class Trade:
    symbol: str
    entry_date: pd.Timestamp
    exit_date: pd.Timestamp
    entry_price: float
    exit_price: float
    shares: float
    pnl: float           # net of all commissions and slippage
    return_pct: float    # net return on cost basis
    bars_held: int
    exit_reason: str

    def as_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "entry_date": self.entry_date.isoformat(),
            "exit_date": self.exit_date.isoformat(),
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "shares": self.shares,
            "pnl": self.pnl,
            "return_pct": self.return_pct,
            "bars_held": self.bars_held,
            "exit_reason": self.exit_reason,
        }


@dataclass
class BacktestResult:
    strategy_name: str
    start: pd.Timestamp
    end: pd.Timestamp
    initial_capital: float
    final_equity: float
    equity_curve: pd.Series
    trades: List[Trade] = field(default_factory=list)
    universe: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        from .metrics import compute_metrics, monthly_returns

        trade_dicts = [t.as_dict() for t in self.trades]
        metrics = compute_metrics(self.equity_curve, trade_dicts)
        return {
            "strategy_name": self.strategy_name,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "initial_capital": self.initial_capital,
            "final_equity": self.final_equity,
            "universe": self.universe,
            "metrics": metrics.as_dict(),
            "monthly_returns": monthly_returns(self.equity_curve),
            "equity_curve": [
                {"date": idx.isoformat(), "equity": float(val)}
                for idx, val in self.equity_curve.items()
            ],
            "trades": [t.as_dict() for t in self.trades],
        }


# ---------------------------------------------------------------------------
# Sizing
# ---------------------------------------------------------------------------

def _compute_position_size(
    sizing: Mapping,
    equity: float,
    cash: float,
    fill_price: float,
    open_position_count: int,
    max_positions: int,
) -> float:
    """Return a number of shares (float; fractional shares allowed) for a new entry."""
    if fill_price <= 0:
        return 0.0
    sizing_type = sizing.get("type", "fixed_pct")
    target_dollars: float
    if sizing_type == "fixed_pct":
        pct = float(sizing.get("pct", 0.10))
        target_dollars = equity * pct
    elif sizing_type == "fixed_dollar":
        target_dollars = float(sizing.get("amount", 1000.0))
    elif sizing_type == "equal_weight":
        slots = max(1, max_positions - open_position_count)
        target_dollars = cash / slots
    else:
        target_dollars = equity * 0.10
    target_dollars = min(target_dollars, cash)
    if target_dollars <= 0:
        return 0.0
    shares = target_dollars / fill_price
    return shares


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

def run_engine(
    strategy: Strategy,
    data: Dict[str, pd.DataFrame],
    initial_capital: float = 100_000.0,
    costs: Optional[CostModel] = None,
) -> BacktestResult:
    """Simulate `strategy` over the provided per-symbol OHLCV frames.

    All frames must already cover the desired date range. Frames missing from
    `data` are silently skipped. Indicators declared on the strategy are
    computed once per frame.
    """
    costs = costs or DEFAULT_COSTS

    # Compute indicators per symbol; align on union calendar.
    enriched: Dict[str, pd.DataFrame] = {}
    for sym in strategy.universe:
        df = data.get(sym.upper())
        if df is None or df.empty:
            continue
        enriched[sym.upper()] = attach_indicators(df, strategy.indicators)

    if not enriched:
        empty = pd.Series(dtype=float)
        return BacktestResult(
            strategy_name=strategy.name,
            start=pd.Timestamp("1970-01-01"),
            end=pd.Timestamp("1970-01-01"),
            initial_capital=initial_capital,
            final_equity=initial_capital,
            equity_curve=empty,
            universe=list(strategy.universe),
        )

    # Shared trading calendar = union of all frames' indices, sorted.
    union_index = sorted(set().union(*(df.index.tolist() for df in enriched.values())))

    # Pre-materialize per-symbol records once (10-30x faster than df.iterrows() / df.iloc[i].to_dict()).
    universe_upper = [sym.upper() for sym in strategy.universe if sym.upper() in enriched]
    per_symbol_records: Dict[str, List[dict]] = {}
    per_symbol_index: Dict[str, Dict[pd.Timestamp, int]] = {}
    for sym, df in enriched.items():
        records = df.to_dict("records")
        per_symbol_records[sym] = records
        per_symbol_index[sym] = {ts: i for i, ts in enumerate(df.index.tolist())}

    cash = float(initial_capital)
    positions: Dict[str, Position] = {}
    closed_trades: List[Trade] = []
    pending_orders: List[dict] = []  # filled at the next bar's open
    pending_buy_symbols: set[str] = set()
    equity_dates: List[pd.Timestamp] = []
    equity_vals: List[float] = []

    for ts in union_index:
        # 1. Execute pending orders at today's open.
        if pending_orders:
            still_pending: List[dict] = []
            still_buy_symbols: set[str] = set()
            cached_mtm: Optional[float] = None
            for order in pending_orders:
                sym = order["symbol"]
                idx = per_symbol_index[sym].get(ts)
                if idx is None:
                    # symbol has no bar today; carry the order to the next bar
                    still_pending.append(order)
                    if order["side"] == "buy":
                        still_buy_symbols.add(sym)
                    continue
                row = per_symbol_records[sym][idx]
                ref_open = float(row.get("open", float("nan")))
                if ref_open != ref_open or ref_open <= 0:  # NaN or non-positive
                    still_pending.append(order)
                    if order["side"] == "buy":
                        still_buy_symbols.add(sym)
                    continue
                if order["side"] == "buy":
                    if len(positions) >= strategy.max_positions:
                        continue
                    fill = costs.fill_price(ref_open, "buy")
                    if cached_mtm is None:
                        cached_mtm = _mark_to_market_equity(
                            cash, positions, ts, per_symbol_index, per_symbol_records
                        )
                    shares = _compute_position_size(
                        strategy.position_sizing,
                        equity=cached_mtm,
                        cash=cash,
                        fill_price=fill,
                        open_position_count=len(positions),
                        max_positions=strategy.max_positions,
                    )
                    if shares <= 0:
                        continue
                    notional = shares * fill
                    commission = costs.commission(shares, fill)
                    if notional + commission > cash:
                        shares = max(0.0, (cash - commission) / fill)
                        if shares <= 0:
                            continue
                        notional = shares * fill
                        commission = costs.commission(shares, fill)
                    cash -= notional + commission
                    cached_mtm = None  # portfolio changed; invalidate
                    positions[sym] = Position(
                        symbol=sym,
                        shares=shares,
                        entry_price=fill,
                        entry_date=ts,
                        entry_bar_index=idx,
                        cost_basis=notional + commission,
                    )
                elif order["side"] == "sell":
                    pos = positions.pop(sym, None)
                    if pos is None:
                        continue
                    fill = costs.fill_price(ref_open, "sell")
                    proceeds = pos.shares * fill
                    commission = costs.commission(pos.shares, fill)
                    cash += proceeds - commission
                    cached_mtm = None
                    pnl = (proceeds - commission) - pos.cost_basis
                    return_pct = pnl / pos.cost_basis if pos.cost_basis > 0 else 0.0
                    bars_held = idx - pos.entry_bar_index
                    closed_trades.append(
                        Trade(
                            symbol=sym,
                            entry_date=pos.entry_date,
                            exit_date=ts,
                            entry_price=pos.entry_price,
                            exit_price=fill,
                            shares=pos.shares,
                            pnl=pnl,
                            return_pct=return_pct,
                            bars_held=bars_held,
                            exit_reason=order.get("reason", "signal"),
                        )
                    )
            pending_orders = still_pending
            pending_buy_symbols = still_buy_symbols

        # 2. Evaluate exits on currently open positions (using today's close).
        for sym in list(positions.keys()):
            idx = per_symbol_index[sym].get(ts)
            if idx is None:
                continue
            records = per_symbol_records[sym]
            row = records[idx]
            prev_row = records[idx - 1] if idx > 0 else None
            pos = positions[sym]
            close = float(row.get("close", float("nan")))
            if close != close:
                continue
            unrealized = (close / pos.entry_price - 1.0) if pos.entry_price > 0 else 0.0
            trade_state = TradeState(
                hold_days=idx - pos.entry_bar_index,
                unrealized_return=unrealized,
            )

            exit_reason = None
            if strategy.stop_loss_pct is not None and unrealized <= -abs(strategy.stop_loss_pct):
                exit_reason = "stop_loss"
            elif strategy.take_profit_pct is not None and unrealized >= abs(strategy.take_profit_pct):
                exit_reason = "take_profit"
            elif evaluate(strategy.exit, row, prev_row, trade_state):
                exit_reason = "signal"

            if exit_reason is not None:
                pending_orders.append({"symbol": sym, "side": "sell", "reason": exit_reason})

        # 3. Evaluate entries (only if we have headroom).
        open_count = len(positions)
        if open_count < strategy.max_positions:
            pending_buys = len(pending_buy_symbols)
            for sym in universe_upper:
                if sym in positions or sym in pending_buy_symbols:
                    continue
                idx = per_symbol_index[sym].get(ts)
                if idx is None:
                    continue
                records = per_symbol_records[sym]
                row = records[idx]
                prev_row = records[idx - 1] if idx > 0 else None
                if evaluate(strategy.entry, row, prev_row):
                    pending_orders.append({"symbol": sym, "side": "buy"})
                    pending_buy_symbols.add(sym)
                    pending_buys += 1
                    if open_count + pending_buys >= strategy.max_positions:
                        break

        # 4. Mark-to-market and record equity.
        equity_dates.append(ts)
        equity_vals.append(
            _mark_to_market_equity(cash, positions, ts, per_symbol_index, per_symbol_records)
        )

    # Force-close any remaining positions at last available close (no slippage on
    # the forced exit — we're past the strategy's control).
    if positions:
        last_ts = union_index[-1]
        for sym, pos in list(positions.items()):
            idx = per_symbol_index[sym].get(last_ts)
            row = per_symbol_records[sym][idx] if idx is not None else None
            close_price = float(row["close"]) if row and "close" in row else pos.entry_price
            commission = costs.commission(pos.shares, close_price)
            proceeds = pos.shares * close_price
            cash += proceeds - commission
            pnl = (proceeds - commission) - pos.cost_basis
            return_pct = pnl / pos.cost_basis if pos.cost_basis > 0 else 0.0
            bars_held = (idx if idx is not None else pos.entry_bar_index) - pos.entry_bar_index
            closed_trades.append(
                Trade(
                    symbol=sym,
                    entry_date=pos.entry_date,
                    exit_date=last_ts,
                    entry_price=pos.entry_price,
                    exit_price=close_price,
                    shares=pos.shares,
                    pnl=pnl,
                    return_pct=return_pct,
                    bars_held=bars_held,
                    exit_reason="end_of_backtest",
                )
            )
            positions.pop(sym)
        equity_vals[-1] = cash

    equity_series = pd.Series(equity_vals, index=equity_dates, dtype=float)

    return BacktestResult(
        strategy_name=strategy.name,
        start=union_index[0] if union_index else pd.Timestamp("1970-01-01"),
        end=union_index[-1] if union_index else pd.Timestamp("1970-01-01"),
        initial_capital=initial_capital,
        final_equity=float(equity_series.iloc[-1]) if not equity_series.empty else initial_capital,
        equity_curve=equity_series,
        trades=closed_trades,
        universe=list(enriched.keys()),
    )


def _mark_to_market_equity(
    cash: float,
    positions: Mapping[str, Position],
    ts: pd.Timestamp,
    per_symbol_index: Mapping[str, Mapping[pd.Timestamp, int]],
    per_symbol_records: Mapping[str, List[dict]],
) -> float:
    total = cash
    for sym, pos in positions.items():
        idx = per_symbol_index[sym].get(ts)
        if idx is None:
            total += pos.shares * pos.entry_price
        else:
            close = per_symbol_records[sym][idx].get("close")
            try:
                val = float(close)
                total += pos.shares * (val if val == val else pos.entry_price)
            except (TypeError, ValueError):
                total += pos.shares * pos.entry_price
    return total
