"""Scoped API keys and hard risk guardrails for the MarketFlux MCP server.

Keys use the format ``mf_mcp_<token>``. Only SHA-256 hashes and short display
prefixes are stored — never plaintext tokens.

Every key enforces Liquid-style boundaries server-side, independent of model prompts:
  * Scopes: ``read`` | ``propose`` | ``paper_trade``
  * ``max_order_notional`` — per-order USD ceiling
  * ``max_total_notional`` — cumulative notional cap (atomically incremented)
  * ``allowed_symbols``    — optional ticker allowlist (empty = all)
  * ``expires_at``         — mandatory expiry (1..90 days, default 30)
  * ``revoked``            — instant kill switch

Storage:
  * Primary: Supabase Postgres via shared asyncpg pool (`sql/mcp_keys_schema.sql`).
  * Fallback: thread-safe in-memory store (local dev / unit tests when no PG DSN).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from vnext.fundos_pg_client import get_pg_pool, is_pg_configured

logger = logging.getLogger(__name__)

VALID_SCOPES = ("read", "propose", "paper_trade")
KEY_PREFIX_TAG = "mf_mcp_"
MIN_EXPIRY_DAYS = 1
MAX_EXPIRY_DAYS = 90
DEFAULT_EXPIRY_DAYS = 30

_SCHEMA_APPLIED = False

# In-memory fallback (used when Postgres is not configured — e.g. unit tests).
_mem_keys: Dict[str, Dict[str, Any]] = {}  # id -> record
_mem_hash_index: Dict[str, str] = {}  # key_hash -> id
_mem_audit: List[Dict[str, Any]] = []


def reset_memory_store() -> None:
    """Clear in-memory MCP key and audit stores (intended for tests)."""
    _mem_keys.clear()
    _mem_hash_index.clear()
    _mem_audit.clear()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _normalize_scopes(scopes: Optional[Sequence[str]]) -> List[str]:
    if not scopes:
        return ["read"]
    cleaned = []
    for s in scopes:
        val = str(s).strip().lower()
        if val in VALID_SCOPES and val not in cleaned:
            cleaned.append(val)
    if not cleaned:
        raise ValueError(f"At least one valid scope required: {', '.join(VALID_SCOPES)}")
    return cleaned


def _normalize_symbols(symbols: Optional[Sequence[str]]) -> List[str]:
    if not symbols:
        return []
    out: List[str] = []
    for s in symbols:
        sym = str(s).strip().upper()
        if sym and sym not in out:
            out.append(sym)
    return out


def _public_record(rec: Dict[str, Any]) -> Dict[str, Any]:
    """Never expose key_hash externally."""
    exp = rec.get("expires_at")
    last = rec.get("last_used_at")
    created = rec.get("created_at")
    return {
        "id": str(rec["id"]),
        "user_id": rec["user_id"],
        "name": rec["name"],
        "key_prefix": rec["key_prefix"],
        "scopes": list(rec.get("scopes") or []),
        "max_order_notional": float(rec.get("max_order_notional") or 0),
        "max_total_notional": float(rec.get("max_total_notional") or 0),
        "spent_notional": float(rec.get("spent_notional") or 0),
        "remaining_notional": max(
            0.0, float(rec.get("max_total_notional") or 0) - float(rec.get("spent_notional") or 0)
        ),
        "allowed_symbols": list(rec.get("allowed_symbols") or []),
        "expires_at": exp.isoformat() if isinstance(exp, datetime) else exp,
        "revoked": bool(rec.get("revoked", False)),
        "last_used_at": last.isoformat() if isinstance(last, datetime) else last,
        "created_at": created.isoformat() if isinstance(created, datetime) else created,
    }


async def ensure_schema() -> None:
    global _SCHEMA_APPLIED
    if _SCHEMA_APPLIED or not is_pg_configured():
        return
    sql = (Path(__file__).parent / "sql" / "mcp_keys_schema.sql").read_text()
    pool = await get_pg_pool()
    async with pool.acquire() as conn:
        await conn.execute(sql)
    _SCHEMA_APPLIED = True
    logger.info("mcp_keys: Postgres schema ensured")


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------
async def create_key(
    *,
    user_id: str,
    name: str,
    scopes: Optional[Sequence[str]] = None,
    max_order_notional: float = 5000.0,
    max_total_notional: float = 25000.0,
    allowed_symbols: Optional[Sequence[str]] = None,
    expires_in_days: int = DEFAULT_EXPIRY_DAYS,
) -> Dict[str, Any]:
    """Mint a new scoped MCP key. Returns the plaintext key ONCE."""
    clean_name = (name or "").strip()[:80]
    if not clean_name:
        raise ValueError("name is required")
    clean_scopes = _normalize_scopes(scopes)
    clean_symbols = _normalize_symbols(allowed_symbols)
    days = min(max(int(expires_in_days), MIN_EXPIRY_DAYS), MAX_EXPIRY_DAYS)
    max_order = float(max_order_notional)
    max_total = float(max_total_notional)
    if max_order < 0 or max_total < 0:
        raise ValueError("notional caps must be >= 0")

    raw_key = f"{KEY_PREFIX_TAG}{secrets.token_urlsafe(24)}"
    key_prefix = raw_key[:14]
    key_hash = _hash_key(raw_key)
    key_id = str(uuid.uuid4())
    now = _now()
    expires_at = now + timedelta(days=days)

    rec = {
        "id": key_id,
        "user_id": user_id,
        "name": clean_name,
        "key_prefix": key_prefix,
        "key_hash": key_hash,
        "scopes": clean_scopes,
        "max_order_notional": max_order,
        "max_total_notional": max_total,
        "spent_notional": 0.0,
        "allowed_symbols": clean_symbols,
        "expires_at": expires_at,
        "revoked": False,
        "last_used_at": None,
        "created_at": now,
    }

    if is_pg_configured():
        await ensure_schema()
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO mcp_api_keys (
                       id, user_id, name, key_prefix, key_hash, scopes,
                       max_order_notional, max_total_notional, spent_notional,
                       allowed_symbols, expires_at, revoked, created_at
                   ) VALUES (
                       $1::uuid, $2, $3, $4, $5, $6,
                       $7, $8, 0, $9, $10, false, $11
                   )""",
                key_id, user_id, clean_name, key_prefix, key_hash, clean_scopes,
                max_order, max_total, clean_symbols, expires_at, now,
            )
    else:
        _mem_keys[key_id] = rec
        _mem_hash_index[key_hash] = key_id

    return {"key": raw_key, "meta": _public_record(rec)}


async def list_keys(user_id: str) -> List[Dict[str, Any]]:
    if is_pg_configured():
        await ensure_schema()
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM mcp_api_keys WHERE user_id = $1 ORDER BY created_at DESC LIMIT 100",
                user_id,
            )
        return [_public_record(dict(r)) for r in rows]
    rows = [r for r in _mem_keys.values() if r["user_id"] == user_id]
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    return [_public_record(r) for r in rows]


async def revoke_key(user_id: str, key_id: str) -> bool:
    """Instant kill switch for an MCP key."""
    if is_pg_configured():
        await ensure_schema()
        try:
            uuid.UUID(key_id)
        except ValueError:
            return False
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            tag = await conn.execute(
                "UPDATE mcp_api_keys SET revoked = true WHERE id = $1::uuid AND user_id = $2",
                key_id, user_id,
            )
        return tag.endswith("1")
    rec = _mem_keys.get(key_id)
    if not rec or rec["user_id"] != user_id:
        return False
    rec["revoked"] = True
    return True


async def verify_key(raw_key: str) -> Optional[Dict[str, Any]]:
    """Authenticate a bearer key and verify it is active and unexpired."""
    if not raw_key or not raw_key.startswith(KEY_PREFIX_TAG):
        return None
    candidate_hash = _hash_key(raw_key)
    now = _now()

    if is_pg_configured():
        await ensure_schema()
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM mcp_api_keys WHERE key_hash = $1",
                candidate_hash,
            )
            if not row:
                return None
            if not hmac.compare_digest(row["key_hash"], candidate_hash):
                return None
            if row["revoked"] or row["expires_at"] <= now:
                return None
            await conn.execute(
                "UPDATE mcp_api_keys SET last_used_at = $2 WHERE id = $1",
                row["id"], now,
            )
        return _public_record(dict(row))

    key_id = _mem_hash_index.get(candidate_hash)
    if not key_id:
        return None
    rec = _mem_keys.get(key_id)
    if not rec or not hmac.compare_digest(rec["key_hash"], candidate_hash):
        return None
    if rec["revoked"] or rec["expires_at"] <= now:
        return None
    rec["last_used_at"] = now
    return _public_record(rec)


# ---------------------------------------------------------------------------
# Guardrail enforcement
# ---------------------------------------------------------------------------
def check_trade_guardrails(
    key_meta: Dict[str, Any],
    *,
    symbol: str,
    notional: float,
) -> Optional[str]:
    """Return an error string if the order violates the key's hard caps, else None."""
    sym = (symbol or "").strip().upper()
    allowed = key_meta.get("allowed_symbols") or []
    if allowed and sym not in allowed:
        return f"Symbol {sym} is not in this MCP key's allowlist ({', '.join(allowed)})."
    max_order = float(key_meta.get("max_order_notional") or 0)
    if max_order > 0 and notional > max_order:
        return f"Order notional ${notional:,.2f} exceeds key per-order cap of ${max_order:,.2f}."
    max_total = float(key_meta.get("max_total_notional") or 0)
    spent = float(key_meta.get("spent_notional") or 0)
    if max_total > 0 and (spent + notional) > max_total:
        remaining = max(0.0, max_total - spent)
        return (
            f"Order notional ${notional:,.2f} exceeds key remaining cumulative budget "
            f"(${remaining:,.2f} left of ${max_total:,.2f})."
        )
    return None


async def reserve_notional(key_id: str, notional: float) -> bool:
    """Atomically reserve cumulative notional budget for a paper_trade execution."""
    if notional <= 0:
        return True
    if is_pg_configured():
        await ensure_schema()
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """UPDATE mcp_api_keys
                   SET spent_notional = spent_notional + $2
                   WHERE id = $1::uuid
                     AND revoked = false
                     AND expires_at > now()
                     AND (max_total_notional = 0 OR spent_notional + $2 <= max_total_notional)
                   RETURNING id""",
                key_id, round(float(notional), 2),
            )
        return row is not None

    rec = _mem_keys.get(key_id)
    if not rec or rec["revoked"] or rec["expires_at"] <= _now():
        return False
    max_total = float(rec["max_total_notional"] or 0)
    if max_total > 0 and rec["spent_notional"] + notional > max_total:
        return False
    rec["spent_notional"] += round(float(notional), 2)
    return True


async def release_notional(key_id: str, notional: float) -> None:
    """Refund reserved notional if the broker rejected the order."""
    if notional <= 0:
        return
    if is_pg_configured():
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """UPDATE mcp_api_keys
                   SET spent_notional = GREATEST(0, spent_notional - $2)
                   WHERE id = $1::uuid""",
                key_id, round(float(notional), 2),
            )
        return
    rec = _mem_keys.get(key_id)
    if rec:
        rec["spent_notional"] = max(0.0, rec["spent_notional"] - round(float(notional), 2))


async def log_audit(
    *,
    key_id: Optional[str],
    user_id: str,
    tool: str,
    ok: bool,
    notional: float = 0.0,
    detail: Optional[Dict[str, Any]] = None,
) -> None:
    now = _now()
    if is_pg_configured():
        try:
            await ensure_schema()
            pool = await get_pg_pool()
            async with pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO mcp_audit_log (key_id, user_id, tool, ok, notional, detail, created_at)
                       VALUES ($1::uuid, $2, $3, $4, $5, $6::jsonb, $7)""",
                    key_id, user_id, tool, ok, round(float(notional), 2),
                    json.dumps(detail or {}, default=str), now,
                )
        except Exception as exc:
            logger.warning("mcp_keys: audit insert failed: %s", exc)
        return
    _mem_audit.append({
        "key_id": key_id,
        "user_id": user_id,
        "tool": tool,
        "ok": ok,
        "notional": round(float(notional), 2),
        "detail": detail or {},
        "created_at": now.isoformat(),
    })


async def list_audit(user_id: str, limit: int = 100) -> List[Dict[str, Any]]:
    limit = min(max(int(limit), 1), 250)
    if is_pg_configured():
        await ensure_schema()
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT id, key_id, tool, ok, notional, detail, created_at
                   FROM mcp_audit_log WHERE user_id = $1
                   ORDER BY created_at DESC LIMIT $2""",
                user_id, limit,
            )
        out = []
        for r in rows:
            d = r["detail"]
            if isinstance(d, str):
                try:
                    d = json.loads(d)
                except json.JSONDecodeError:
                    pass
            out.append({
                "id": r["id"],
                "key_id": str(r["key_id"]) if r["key_id"] else None,
                "tool": r["tool"],
                "ok": bool(r["ok"]),
                "notional": float(r["notional"] or 0),
                "detail": d or {},
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            })
        return out
    rows = [r for r in _mem_audit if r["user_id"] == user_id]
    rows.reverse()
    return rows[:limit]
