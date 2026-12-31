"""Alpaca client for MarketFlux — dual-mode (Trading API / Broker API).

Modes (set via ALPACA_MODE env var):
  "trading" (default) — single shared paper account, TradingClient(paper=True)
  "broker"           — per-user sub-accounts via BrokerClient(sandbox=True)

Trading mode keys: APCA_API_KEY_ID + APCA_API_SECRET_KEY
Broker mode keys:  ALPACA_BROKER_API_KEY + ALPACA_BROKER_API_SECRET

All functions are synchronous; call them with asyncio.to_thread().
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_client_lock = threading.Lock()
_cache_lock = threading.Lock()

_trading_client = None
_broker_client = None
_data_client = None

# Fast in-process TTL caches (monotonic timestamp -> value)
_price_cache: Dict[str, Tuple[float, float]] = {}
_account_cache: Optional[Tuple[float, Dict[str, Any]]] = None
_positions_cache: Optional[Tuple[float, List[Dict[str, Any]]]] = None

PRICE_CACHE_TTL = float(os.getenv("ALPACA_PRICE_CACHE_TTL", "5.0"))
ACCOUNT_CACHE_TTL = float(os.getenv("ALPACA_ACCOUNT_CACHE_TTL", "2.0"))
POSITIONS_CACHE_TTL = float(os.getenv("ALPACA_POSITIONS_CACHE_TTL", "2.0"))


def invalidate_account_cache() -> None:
    """Drop cached account and positions immediately after any order/close/cancel."""
    global _account_cache, _positions_cache
    with _cache_lock:
        _account_cache = None
        _positions_cache = None


def clear_all_caches() -> None:
    """Clear price, account, and positions caches (useful in tests)."""
    global _account_cache, _positions_cache
    with _cache_lock:
        _price_cache.clear()
        _account_cache = None
        _positions_cache = None


def _first_set(*values):
    """Return the first value that is not None (0 and 0.0 are valid)."""
    for v in values:
        if v is not None:
            return v
    return values[-1] if values else None


def get_alpaca_mode() -> str:
    return os.getenv("ALPACA_MODE", "trading").lower()


def is_broker_mode() -> bool:
    return get_alpaca_mode() == "broker"


def _get_trading_client():
    global _trading_client
    if _trading_client is not None:
        return _trading_client

    with _client_lock:
        if _trading_client is not None:
            return _trading_client

        api_key = os.getenv("APCA_API_KEY_ID") or os.getenv("ALPACA_BROKER_API_KEY")
        secret_key = os.getenv("APCA_API_SECRET_KEY") or os.getenv("ALPACA_BROKER_API_SECRET")

        if not api_key or not secret_key:
            return None

        try:
            from alpaca.trading.client import TradingClient
        except ImportError as exc:
            logger.error(f"alpaca-py trading module is not installed: {exc}. Run: pip install alpaca-py")
            return None

        _trading_client = TradingClient(api_key=api_key, secret_key=secret_key, paper=True)
        return _trading_client


def _get_broker_client():
    global _broker_client
    if _broker_client is not None:
        return _broker_client

    with _client_lock:
        if _broker_client is not None:
            return _broker_client

        api_key = os.getenv("ALPACA_BROKER_API_KEY")
        secret_key = os.getenv("ALPACA_BROKER_API_SECRET")

        if not api_key or not secret_key:
            return None

        try:
            from alpaca.broker.client import BrokerClient
        except ImportError as exc:
            logger.error(f"alpaca-py broker module is not installed: {exc}. Run: pip install alpaca-py")
            return None

        _broker_client = BrokerClient(api_key=api_key, secret_key=secret_key, sandbox=True)
        return _broker_client


def _get_data_client():
    global _data_client
    if _data_client is not None:
        return _data_client

    with _client_lock:
        if _data_client is not None:
            return _data_client

        api_key = os.getenv("APCA_API_KEY_ID")
        secret_key = os.getenv("APCA_API_SECRET_KEY")
        if not api_key or not secret_key:
            return None

        try:
            from alpaca.data.historical import StockHistoricalDataClient
        except ImportError as exc:
            logger.debug(f"alpaca-py data client unavailable: {exc}")
            return None

        _data_client = StockHistoricalDataClient(api_key=api_key, secret_key=secret_key)
        return _data_client


def is_alpaca_configured() -> bool:
    if is_broker_mode():
        return bool(os.getenv("ALPACA_BROKER_API_KEY") and os.getenv("ALPACA_BROKER_API_SECRET"))
    key = os.getenv("APCA_API_KEY_ID") or os.getenv("ALPACA_BROKER_API_KEY")
    secret = os.getenv("APCA_API_SECRET_KEY") or os.getenv("ALPACA_BROKER_API_SECRET")
    return bool(key and secret)


# ---------------------------------------------------------------------------
# Account
# ---------------------------------------------------------------------------

def get_account() -> Optional[Dict[str, Any]]:
    client = _get_trading_client()
    if not client:
        return None
    try:
        account = client.get_account()
        return {
            "account_id": str(account.id) if account.id else None,
            "status": str(account.status) if account.status else None,
            "cash": str(account.cash) if account.cash is not None else "0",
            "buying_power": str(account.buying_power) if account.buying_power is not None else "0",
            "equity": str(account.equity) if account.equity is not None else "0",
            "portfolio_value": str(_first_set(getattr(account, "portfolio_value", None), account.equity, 0)),
            "last_equity": str(_first_set(getattr(account, "last_equity", None), 0)),
            "unrealized_pl": str(_first_set(getattr(account, "unrealized_intraday_pl", None), getattr(account, "unrealized_pl", None), 0)),
            "unrealized_plpc": str(_first_set(getattr(account, "unrealized_intraday_plpc", None), getattr(account, "unrealized_plpc", None), 0)),
            "currency": str(getattr(account, "currency", "USD") or "USD"),
            "created_at": str(account.created_at) if account.created_at else None,
        }
    except Exception as exc:
        logger.error(f"Alpaca get_account failed: {exc}")
        return None


def get_account_cached(ttl: float = ACCOUNT_CACHE_TTL) -> Optional[Dict[str, Any]]:
    """Return cached account snapshot if fresh; otherwise fetch and cache."""
    now = time.monotonic()
    with _cache_lock:
        if _account_cache is not None and (now - _account_cache[0]) < ttl:
            return dict(_account_cache[1])
    acct = get_account()
    if acct is not None:
        with _cache_lock:
            globals()["_account_cache"] = (time.monotonic(), dict(acct))
    return acct


def get_positions_cached(ttl: float = POSITIONS_CACHE_TTL) -> List[Dict[str, Any]]:
    """Return cached open positions if fresh; otherwise fetch and cache."""
    now = time.monotonic()
    with _cache_lock:
        if _positions_cache is not None and (now - _positions_cache[0]) < ttl:
            return [dict(p) for p in _positions_cache[1]]
    positions = get_positions()
    with _cache_lock:
        globals()["_positions_cache"] = (time.monotonic(), [dict(p) for p in positions])
    return positions


def get_latest_price(symbol: str, ttl: float = PRICE_CACHE_TTL, use_yfinance_fallback: bool = True) -> float:
    """Fast quote lookup for pre-trade sizing & compliance checks.

    Order of speed:
      1. In-process TTL cache (microseconds)
      2. Warm cached position price (microseconds)
      3. Alpaca Market Data latest trade/quote (single HTTP keep-alive call)
      4. yfinance fast_info (last-resort fallback when Alpaca data unavailable)
    """
    sym = (symbol or "").strip().upper()
    if not sym:
        return 0.0

    now = time.monotonic()
    with _cache_lock:
        hit = _price_cache.get(sym)
        if hit is not None and (now - hit[0]) < ttl:
            return hit[1]
        if _positions_cache is not None and (now - _positions_cache[0]) < POSITIONS_CACHE_TTL:
            for pos in _positions_cache[1]:
                if pos.get("symbol", "").upper() == sym:
                    try:
                        price = float(pos["current_price"])
                        if price > 0:
                            _price_cache[sym] = (now, price)
                            return price
                    except (KeyError, TypeError, ValueError):
                        pass

    price = 0.0
    data_client = _get_data_client()
    if data_client is not None:
        try:
            from alpaca.data.requests import StockLatestTradeRequest
            res = data_client.get_stock_latest_trade(StockLatestTradeRequest(symbol_or_symbols=sym))
            trade = res.get(sym) if isinstance(res, dict) else res
            if trade is not None and getattr(trade, "price", None):
                price = float(trade.price)
        except Exception as exc:
            logger.debug(f"Alpaca latest trade failed for {sym}: {exc}")

    if price <= 0 and use_yfinance_fallback:
        try:
            import yfinance as yf
            info = yf.Ticker(sym).fast_info
            price = float(getattr(info, "last_price", 0) or 0)
        except Exception:
            price = 0.0

    if price > 0:
        with _cache_lock:
            _price_cache[sym] = (time.monotonic(), price)
    return price


# ---------------------------------------------------------------------------
# Market Clock
# ---------------------------------------------------------------------------

def get_clock() -> Optional[Dict[str, Any]]:
    """Return market open/closed state and the next open/close timestamps."""
    client = _get_trading_client()
    if not client:
        return None
    try:
        clock = client.get_clock()
        return {
            "is_open": bool(clock.is_open),
            "timestamp": str(clock.timestamp) if clock.timestamp else None,
            "next_open": str(clock.next_open) if clock.next_open else None,
            "next_close": str(clock.next_close) if clock.next_close else None,
        }
    except Exception as exc:
        logger.error(f"Alpaca get_clock failed: {exc}")
        return None


# ---------------------------------------------------------------------------
# Order Management
# ---------------------------------------------------------------------------

def submit_market_order(
    symbol: str,
    qty: float,
    side: str,
    time_in_force: str = "day",
) -> Optional[Dict[str, Any]]:
    client = _get_trading_client()
    if not client:
        return None

    from alpaca.trading.requests import MarketOrderRequest
    from alpaca.trading.enums import OrderSide

    order_data = MarketOrderRequest(
        symbol=symbol.upper(),
        qty=qty,
        side=OrderSide.BUY if side.lower() == "buy" else OrderSide.SELL,
        time_in_force=_parse_time_in_force(time_in_force),
    )

    try:
        order = client.submit_order(order_data=order_data)
        invalidate_account_cache()
        return _serialize_order(order)
    except Exception as exc:
        logger.error(f"Alpaca submit_market_order failed: {exc}")
        return None


def submit_limit_order(
    symbol: str,
    qty: float,
    side: str,
    limit_price: float,
    time_in_force: str = "day",
) -> Optional[Dict[str, Any]]:
    client = _get_trading_client()
    if not client:
        return None

    from alpaca.trading.requests import LimitOrderRequest
    from alpaca.trading.enums import OrderSide

    order_data = LimitOrderRequest(
        symbol=symbol.upper(),
        qty=qty,
        side=OrderSide.BUY if side.lower() == "buy" else OrderSide.SELL,
        time_in_force=_parse_time_in_force(time_in_force),
        limit_price=limit_price,
    )

    try:
        order = client.submit_order(order_data=order_data)
        invalidate_account_cache()
        return _serialize_order(order)
    except Exception as exc:
        logger.error(f"Alpaca submit_limit_order failed: {exc}")
        return None


def get_order(order_id: str) -> Optional[Dict[str, Any]]:
    client = _get_trading_client()
    if not client:
        return None
    try:
        order = client.get_order_by_id(order_id)
        return _serialize_order(order)
    except Exception as exc:
        logger.error(f"Alpaca get_order failed: {exc}")
        return None


def list_orders(status: str = "all", limit: int = 50) -> List[Dict[str, Any]]:
    client = _get_trading_client()
    if not client:
        return []

    from alpaca.trading.requests import GetOrdersRequest
    from alpaca.trading.enums import QueryOrderStatus

    status_map = {
        "open": QueryOrderStatus.OPEN,
        "closed": QueryOrderStatus.CLOSED,
        "all": QueryOrderStatus.ALL,
    }

    try:
        orders = client.get_orders(
            filter=GetOrdersRequest(
                status=status_map.get(status, QueryOrderStatus.ALL),
                limit=limit,
            )
        )
        return [_serialize_order(o) for o in orders]
    except Exception as exc:
        logger.error(f"Alpaca list_orders failed: {exc}")
        return []


def cancel_order(order_id: str) -> bool:
    client = _get_trading_client()
    if not client:
        return False
    try:
        client.cancel_order_by_id(order_id)
        invalidate_account_cache()
        return True
    except Exception as exc:
        logger.error(f"Alpaca cancel_order failed: {exc}")
        return False


def cancel_all_orders() -> List[Dict[str, Any]]:
    client = _get_trading_client()
    if not client:
        return []
    try:
        responses = client.cancel_orders()
        invalidate_account_cache()
        return [{"id": str(r.id), "status": str(r.status)} for r in (responses or [])]
    except Exception as exc:
        logger.error(f"Alpaca cancel_all_orders failed: {exc}")
        return []


# ---------------------------------------------------------------------------
# Position Management
# ---------------------------------------------------------------------------

def get_positions() -> List[Dict[str, Any]]:
    client = _get_trading_client()
    if not client:
        return []
    try:
        positions = client.get_all_positions()
        return [_serialize_position(p) for p in positions]
    except Exception as exc:
        logger.error(f"Alpaca get_positions failed: {exc}")
        return []


def close_position(symbol: str, qty: Optional[float] = None) -> Optional[Dict[str, Any]]:
    client = _get_trading_client()
    if not client:
        return None
    try:
        if qty is not None:
            from alpaca.trading.requests import ClosePositionRequest
            order = client.close_position(
                symbol_or_asset_id=symbol.upper(),
                close_options=ClosePositionRequest(qty=str(qty)),
            )
        else:
            order = client.close_position(symbol_or_asset_id=symbol.upper())
        invalidate_account_cache()
        return _serialize_order(order)
    except Exception as exc:
        logger.error(f"Alpaca close_position failed for {symbol}: {exc}")
        return None


def close_all_positions() -> List[Dict[str, Any]]:
    client = _get_trading_client()
    if not client:
        return []
    try:
        orders = client.close_all_positions(cancel_orders=True)
        invalidate_account_cache()
        return [_serialize_order(o) for o in (orders or [])]
    except Exception as exc:
        logger.error(f"Alpaca close_all_positions failed: {exc}")
        return []


# ---------------------------------------------------------------------------
# Portfolio History
# ---------------------------------------------------------------------------

def get_portfolio_history(
    period: str = "1M",
    timeframe: str = "1D",
) -> Optional[Dict[str, Any]]:
    client = _get_trading_client()
    if not client:
        return None

    from alpaca.trading.requests import GetPortfolioHistoryRequest

    try:
        history = client.get_portfolio_history(
            history_filter=GetPortfolioHistoryRequest(period=period, timeframe=timeframe)
        )
        return {
            "timestamp": list(history.timestamp) if history.timestamp else [],
            "equity": list(history.equity) if history.equity else [],
            "profit_loss": list(history.profit_loss) if history.profit_loss else [],
            "profit_loss_pct": list(history.profit_loss_pct) if history.profit_loss_pct else [],
            "base_value": float(history.base_value) if history.base_value else 0,
            "timeframe": timeframe,
        }
    except Exception as exc:
        logger.error(f"Alpaca get_portfolio_history failed: {exc}")
        return None


# ---------------------------------------------------------------------------
# Asset lookup
# ---------------------------------------------------------------------------

def get_asset(symbol: str) -> Optional[Dict[str, Any]]:
    client = _get_trading_client()
    if not client:
        return None
    try:
        asset = client.get_asset(symbol_or_asset_id=symbol.upper())
        return {
            "id": str(asset.id) if asset.id else None,
            "symbol": asset.symbol,
            "name": getattr(asset, "name", None),
            "tradable": bool(asset.tradable),
            "status": str(asset.status) if asset.status else None,
            "exchange": str(asset.exchange) if asset.exchange else None,
            "asset_class": str(asset.asset_class) if asset.asset_class else None,
        }
    except Exception as exc:
        logger.error(f"Alpaca get_asset failed for {symbol}: {exc}")
        return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_time_in_force(tif: str):
    from alpaca.trading.enums import TimeInForce

    return {
        "day": TimeInForce.DAY,
        "gtc": TimeInForce.GTC,
        "ioc": TimeInForce.IOC,
        "fok": TimeInForce.FOK,
    }.get(tif.lower(), TimeInForce.DAY)


def _serialize_order(order) -> Dict[str, Any]:
    oid = str(order.id) if order.id else None
    return {
        "id": oid,
        "order_id": oid,
        "symbol": order.symbol,
        "qty": str(order.qty) if order.qty is not None else None,
        "filled_qty": str(order.filled_qty) if order.filled_qty is not None else "0",
        "side": str(order.side) if order.side else None,
        "type": str(order.type) if order.type else None,
        "time_in_force": str(order.time_in_force) if order.time_in_force else None,
        "status": str(order.status) if order.status else None,
        "limit_price": str(order.limit_price) if order.limit_price else None,
        "stop_price": str(order.stop_price) if order.stop_price else None,
        "filled_avg_price": str(order.filled_avg_price) if order.filled_avg_price else None,
        "created_at": str(order.created_at) if order.created_at else None,
        "updated_at": str(order.updated_at) if order.updated_at else None,
        "submitted_at": str(order.submitted_at) if order.submitted_at else None,
        "filled_at": str(order.filled_at) if order.filled_at else None,
    }


def _serialize_position(position) -> Dict[str, Any]:
    return {
        "symbol": position.symbol,
        "qty": str(position.qty) if position.qty is not None else "0",
        "side": str(position.side) if position.side else None,
        "avg_entry_price": str(position.avg_entry_price) if position.avg_entry_price is not None else "0",
        "market_value": str(position.market_value) if position.market_value is not None else "0",
        "cost_basis": str(position.cost_basis) if position.cost_basis is not None else "0",
        "unrealized_pl": str(position.unrealized_pl) if position.unrealized_pl is not None else "0",
        "unrealized_plpc": str(position.unrealized_plpc) if position.unrealized_plpc is not None else "0",
        "current_price": str(position.current_price) if position.current_price is not None else "0",
        "lastday_price": str(position.lastday_price) if position.lastday_price is not None else "0",
        "change_today": str(position.change_today) if position.change_today is not None else "0",
        "asset_id": str(position.asset_id) if position.asset_id else None,
    }


# ===========================================================================
# BROKER MODE — per-user sub-account management
# ===========================================================================

def broker_create_trading_account(
    given_name: str,
    family_name: str,
    email: str,
) -> Optional[Dict[str, Any]]:
    """Create an Alpaca sub-account for a user (broker/sandbox mode only)."""
    client = _get_broker_client()
    if not client:
        return None

    from alpaca.broker.requests import (
        CreateAccountRequest,
        Contact,
        Identity,
        Disclosures,
        Agreement,
    )
    from alpaca.broker.enums import TaxIdType, FundingSource, AgreementType

    contact_data = Contact(
        email_address=email,
        phone_number="555-555-5555",
        street_address=["123 Paper Trade St"],
        city="New York",
        state="NY",
        postal_code="10001",
        country="USA",
    )

    identity_data = Identity(
        given_name=given_name,
        family_name=family_name,
        date_of_birth="1990-01-01",
        tax_id="000-00-0000",
        tax_id_type=TaxIdType.USA_SSN,
        country_of_citizenship="USA",
        country_of_birth="USA",
        country_of_tax_residence="USA",
        funding_source=[FundingSource.EMPLOYMENT_INCOME],
    )

    disclosure_data = Disclosures(
        is_control_person=False,
        is_affiliated_exchange_or_finra=False,
        is_politically_exposed=False,
        immediate_family_exposed=False,
    )

    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    agreement_data = [
        Agreement(agreement=AgreementType.MARGIN, signed_at=now_str, ip_address="127.0.0.1"),
        Agreement(agreement=AgreementType.ACCOUNT, signed_at=now_str, ip_address="127.0.0.1"),
        Agreement(agreement=AgreementType.CUSTOMER, signed_at=now_str, ip_address="127.0.0.1"),
    ]

    try:
        account = client.create_account(
            CreateAccountRequest(
                contact=contact_data,
                identity=identity_data,
                disclosures=disclosure_data,
                agreements=agreement_data,
            )
        )
        return {
            "account_id": str(account.id),
            "status": str(account.status),
            "currency": str(account.currency) if account.currency else "USD",
            "created_at": str(account.created_at) if account.created_at else None,
        }
    except Exception as exc:
        logger.error(f"Broker create_account failed: {exc}")
        return None


def broker_get_account(account_id: str) -> Optional[Dict[str, Any]]:
    """Get sub-account details (broker mode)."""
    client = _get_broker_client()
    if not client:
        return None
    try:
        account = client.get_account_by_id(account_id)
        return {
            "account_id": str(account.id),
            "status": str(account.status),
            "cash": str(account.cash) if account.cash is not None else "0",
            "buying_power": str(account.buying_power) if account.buying_power is not None else "0",
            "equity": str(account.equity) if account.equity is not None else "0",
            "portfolio_value": str(account.portfolio_value) if account.portfolio_value is not None else "0",
            "last_equity": str(account.last_equity) if account.last_equity is not None else "0",
            "unrealized_pl": str(getattr(account, "unrealized_pl", 0) or 0),
            "unrealized_plpc": str(getattr(account, "unrealized_plpc", 0) or 0),
            "currency": str(account.currency) if account.currency else "USD",
            "created_at": str(account.created_at) if account.created_at else None,
        }
    except Exception as exc:
        logger.error(f"Broker get_account failed for {account_id}: {exc}")
        return None


def broker_submit_market_order(
    account_id: str,
    symbol: str,
    qty: float,
    side: str,
    time_in_force: str = "day",
    order_type: str = "market",
    limit_price: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Submit an order for a sub-account (broker mode). Supports market and limit."""
    client = _get_broker_client()
    if not client:
        return None

    from alpaca.trading.enums import OrderSide

    try:
        if order_type == "limit" and limit_price is not None:
            from alpaca.broker.requests import LimitOrderRequest
            order_data = LimitOrderRequest(
                symbol=symbol.upper(),
                qty=qty,
                side=OrderSide.BUY if side.lower() == "buy" else OrderSide.SELL,
                time_in_force=_parse_time_in_force(time_in_force),
                limit_price=limit_price,
            )
        else:
            from alpaca.broker.requests import MarketOrderRequest
            order_data = MarketOrderRequest(
                symbol=symbol.upper(),
                qty=qty,
                side=OrderSide.BUY if side.lower() == "buy" else OrderSide.SELL,
                time_in_force=_parse_time_in_force(time_in_force),
            )

        order = client.submit_order_for_account(account_id=account_id, order_data=order_data)
        return _serialize_order(order)
    except Exception as exc:
        logger.error(f"Broker submit_order failed: {exc}")
        return None


def broker_get_positions(account_id: str) -> List[Dict[str, Any]]:
    """Get positions for a sub-account (broker mode)."""
    client = _get_broker_client()
    if not client:
        return []
    try:
        positions = client.get_all_positions_for_account(account_id=account_id)
        return [_serialize_position(p) for p in positions]
    except Exception as exc:
        logger.error(f"Broker get_positions failed for {account_id}: {exc}")
        return []


def broker_list_orders(account_id: str, status: str = "all", limit: int = 50) -> List[Dict[str, Any]]:
    """List orders for a sub-account (broker mode)."""
    client = _get_broker_client()
    if not client:
        return []

    from alpaca.trading.requests import GetOrdersRequest
    from alpaca.trading.enums import QueryOrderStatus

    status_map = {
        "open": QueryOrderStatus.OPEN,
        "closed": QueryOrderStatus.CLOSED,
        "all": QueryOrderStatus.ALL,
    }

    try:
        orders = client.get_orders_for_account(
            account_id=account_id,
            filter=GetOrdersRequest(status=status_map.get(status, QueryOrderStatus.ALL), limit=limit),
        )
        return [_serialize_order(o) for o in orders]
    except Exception as exc:
        logger.error(f"Broker list_orders failed for {account_id}: {exc}")
        return []


def broker_cancel_order(account_id: str, order_id: str) -> bool:
    """Cancel an order for a sub-account (broker mode)."""
    client = _get_broker_client()
    if not client:
        return False
    try:
        client.cancel_order_for_account_by_id(account_id=account_id, order_id=order_id)
        return True
    except Exception as exc:
        logger.error(f"Broker cancel_order failed: {exc}")
        return False


def broker_get_order(account_id: str, order_id: str) -> Optional[Dict[str, Any]]:
    """Fetch a single order strictly scoped to `account_id` (broker mode)."""
    client = _get_broker_client()
    if not client:
        return None
    try:
        order = client.get_order_for_account_by_id(account_id=account_id, order_id=order_id)
        return _serialize_order(order)
    except Exception as exc:
        logger.error(f"Broker get_order failed for {account_id}/{order_id}: {exc}")
        return None


def broker_cancel_all_orders(account_id: str) -> List[Dict[str, Any]]:
    """Cancel all open orders strictly scoped to `account_id` (broker mode)."""
    client = _get_broker_client()
    if not client:
        return []
    try:
        responses = client.cancel_orders_for_account(account_id=account_id)
        return [{"id": str(r.id), "status": str(r.status)} for r in (responses or [])]
    except Exception as exc:
        logger.error(f"Broker cancel_all_orders failed for {account_id}: {exc}")
        return []


def broker_close_all_positions(account_id: str) -> List[Dict[str, Any]]:
    """Liquidate all positions strictly scoped to `account_id` (broker mode)."""
    client = _get_broker_client()
    if not client:
        return []
    try:
        orders = client.close_all_positions_for_account(account_id=account_id, cancel_orders=True)
        return [_serialize_order(o) for o in (orders or [])]
    except Exception as exc:
        logger.error(f"Broker close_all_positions failed for {account_id}: {exc}")
        return []


def broker_close_position(account_id: str, symbol: str, qty: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Close a position for a sub-account (broker mode). Supports partial close via qty."""
    client = _get_broker_client()
    if not client:
        return None
    try:
        kwargs: Dict[str, Any] = {"account_id": account_id, "symbol_or_asset_id": symbol.upper()}
        if qty is not None:
            from alpaca.trading.requests import ClosePositionRequest
            kwargs["close_options"] = ClosePositionRequest(qty=str(qty))
        order = client.close_position_for_account(**kwargs)
        return _serialize_order(order)
    except Exception as exc:
        logger.error(f"Broker close_position failed for {symbol}: {exc}")
        return None


def broker_get_order(account_id: str, order_id: str) -> Optional[Dict[str, Any]]:
    """Get a single order for a sub-account (broker mode). Scoped to the
    sub-account so users can never see another user's orders."""
    client = _get_broker_client()
    if not client:
        return None
    try:
        order = client.get_order_for_account_by_id(account_id=account_id, order_id=order_id)
        return _serialize_order(order)
    except Exception as exc:
        logger.error(f"Broker get_order failed for {account_id}: {exc}")
        return None


def broker_cancel_all_orders(account_id: str) -> List[Dict[str, Any]]:
    """Cancel all open orders for a sub-account (broker mode). Scoped to the
    sub-account — never touches other users' orders."""
    client = _get_broker_client()
    if not client:
        return []
    try:
        responses = client.cancel_orders_for_account(account_id=account_id)
        return [{"id": str(r.id), "status": str(r.status)} for r in (responses or [])]
    except Exception as exc:
        logger.error(f"Broker cancel_all_orders failed for {account_id}: {exc}")
        return []


def broker_close_all_positions(account_id: str) -> List[Dict[str, Any]]:
    """Liquidate all positions for a sub-account (broker mode). Scoped to the
    sub-account — never touches other users' positions."""
    client = _get_broker_client()
    if not client:
        return []
    try:
        orders = client.close_all_positions_for_account(account_id=account_id, cancel_orders=True)
        return [_serialize_order(o) for o in (orders or [])]
    except Exception as exc:
        logger.error(f"Broker close_all_positions failed for {account_id}: {exc}")
        return []


def broker_get_portfolio_history(
    account_id: str,
    period: str = "1M",
    timeframe: str = "1D",
) -> Optional[Dict[str, Any]]:
    """Get portfolio history for a sub-account (broker mode)."""
    client = _get_broker_client()
    if not client:
        return None

    from alpaca.trading.requests import GetPortfolioHistoryRequest

    try:
        history = client.get_portfolio_history_for_account(
            account_id=account_id,
            history_filter=GetPortfolioHistoryRequest(period=period, timeframe=timeframe),
        )
        return {
            "timestamp": list(history.timestamp) if history.timestamp else [],
            "equity": list(history.equity) if history.equity else [],
            "profit_loss": list(history.profit_loss) if history.profit_loss else [],
            "profit_loss_pct": list(history.profit_loss_pct) if history.profit_loss_pct else [],
            "base_value": float(history.base_value) if history.base_value else 0,
            "timeframe": timeframe,
        }
    except Exception as exc:
        logger.error(f"Broker get_portfolio_history failed: {exc}")
        return None
