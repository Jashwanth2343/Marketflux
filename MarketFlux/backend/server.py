from fastapi import FastAPI, APIRouter, HTTPException, Request, Response, BackgroundTasks, UploadFile, File, Header
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import re
import hashlib
import logging
import uuid
import asyncio
from pathlib import Path
from pydantic import BaseModel, Field, field_validator
from typing import List, Optional, Dict
from datetime import datetime, timezone, timedelta
import bcrypt
import jwt
import httpx
from fastapi.responses import StreamingResponse, JSONResponse
from database import initialize_indexes
from cache import cache_get as redis_cache_get, cache_set as redis_cache_set

from news_scraper import fetch_all_feeds, store_articles
from market_data import (
    get_market_overview, get_top_movers, get_stock_info,
    get_stock_chart, search_tickers, get_ticker_news,
    get_rich_stock_data, get_price_analysis,
    filter_stocks_from_universe, search_all_stocks,
    get_heatmap_data, sanitize_for_json
)
from ai_service import (
    generate_summary, ai_chat, ai_screen_stocks, generate_screener_summary, rebalance_portfolio,
    get_gemini_model
)
from agent_router import run_agent_pipeline

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

import certifi

# MongoDB — required: auth sessions, trades, portfolios, watchlists, and all
# copilot/pilot state live here. Fail with an actionable message (not a bare
# KeyError) when it is missing so deploy-from-docs doesn't crash cryptically.
mongo_url = os.environ.get("MONGO_URL", "")
db_name = os.environ.get("DB_NAME", "marketflux")
if not mongo_url:
    raise RuntimeError(
        "MONGO_URL environment variable is not set. The MarketFlux backend requires "
        "MongoDB for auth sessions, trades, portfolios, watchlists, and copilot state. "
        "Set MONGO_URL (e.g. mongodb://127.0.0.1:27017) and optionally DB_NAME in "
        "backend/.env — see backend/.env.example for the full list."
    )
if "mongodb+srv" in mongo_url:
    client = AsyncIOMotorClient(mongo_url, tls=True, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=5000)
else:
    client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000)
db = client[db_name]

# JWT — required unless Supabase Auth is configured as primary
_raw_jwt_secret = os.environ.get('JWT_SECRET') or os.environ.get('JWT_SECRET_KEY')
_supabase_url = os.environ.get('SUPABASE_URL', '')
_supabase_service_key = os.environ.get('SUPABASE_SERVICE_KEY', '')
# Auth works with EITHER the service_role key OR the anon/publishable key:
# Supabase's auth.get_user(jwt) validates the token server-side regardless of
# which client key is used. Requiring the service key here was the bug that
# 401'd every logged-in user when only the anon key was configured.
_supabase_anon_key = os.environ.get('SUPABASE_ANON_KEY', '')
_supabase_auth_enabled = bool(_supabase_url and (_supabase_service_key or _supabase_anon_key))

if not _raw_jwt_secret or len(_raw_jwt_secret) < 32:
    if not _supabase_auth_enabled:
        raise RuntimeError(
            "SECURITY: JWT_SECRET env var is missing or too short (must be ≥32 chars). "
            "Either set JWT_SECRET or configure SUPABASE_URL plus SUPABASE_SERVICE_KEY "
            "(or SUPABASE_ANON_KEY)."
        )
    import secrets as _secrets
    import logging as _logging
    _raw_jwt_secret = _raw_jwt_secret or _secrets.token_hex(32)
    _logging.getLogger(__name__).warning(
        "JWT_SECRET is not set — using a random secret. "
        "Sessions issued via the Mongo auth path will be invalidated on every server restart. "
        "Set JWT_SECRET in your .env to persist sessions across restarts."
    )

JWT_SECRET = _raw_jwt_secret
JWT_ALGORITHM = "HS256"

# ---------------------------------------------------------------------------
# Security helpers
# ---------------------------------------------------------------------------
_TICKER_RE = re.compile(r'^[A-Z0-9.\-\^]{1,10}$')

def validate_ticker(ticker: str) -> str:
    """Validate and normalise a ticker symbol. Raises 422 if invalid."""
    t = ticker.upper().strip()
    if not _TICKER_RE.match(t):
        raise HTTPException(422, f"Invalid ticker symbol: {ticker!r}")
    return t

def _hash_ip(ip: str) -> str:
    """Return a SHA-256 prefix of an IP for anonymous user IDs (GDPR-safe)."""
    return "anon_" + hashlib.sha256(ip.encode()).hexdigest()[:16]

from starlette.middleware.base import BaseHTTPMiddleware
class LimitRequestSizeMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path.startswith(("/api/ai/", "/api/portfolio", "/api/streams", "/api/parse")):
            content_length = request.headers.get("content-length")
            if content_length and int(content_length) > 1048576:
                return Response("Request too large", status_code=413)
        return await call_next(request)

try:
    from fastapi.responses import ORJSONResponse
    app = FastAPI(default_response_class=ORJSONResponse)
except ImportError:  # orjson not installed — plain JSON still works
    app = FastAPI()
app.add_middleware(LimitRequestSizeMiddleware)
# Treat an empty/whitespace ALLOWED_ORIGINS the same as unset — otherwise the
# split produces [''] and CORS silently blocks the local frontend (a "Failed to
# fetch" footgun). Always include the localhost dev origins as a baseline.
_is_prod = os.environ.get("NODE_ENV", "").lower() == "production"
_DEFAULT_ORIGINS = ["http://localhost:3000", "http://127.0.0.1:3000"]
_origins_env = os.environ.get('ALLOWED_ORIGINS', '').strip()
_allowed_origins = [o.strip() for o in _origins_env.split(',') if o.strip()]
if not _allowed_origins:
    _allowed_origins = list(_DEFAULT_ORIGINS)
elif not _is_prod:
    # In dev append localhost defaults so a port mismatch never silently
    # breaks the local frontend; in prod ALLOWED_ORIGINS is authoritative.
    for _o in _DEFAULT_ORIGINS:
        if _o not in _allowed_origins:
            _allowed_origins.append(_o)
_cors_kwargs: dict = {
    "allow_origins": _allowed_origins,
    "allow_credentials": True,
    "allow_methods": ["*"],
    "allow_headers": ["*"],
}
if not _is_prod:
    # Accept the dev frontend on any localhost/127.0.0.1 port.
    _cors_kwargs["allow_origin_regex"] = r"https?://(localhost|127\.0\.0\.1)(:\d+)?"
app.add_middleware(CORSMiddleware, **_cors_kwargs)


def _cors_headers_for(request: Request) -> dict:
    """CORS headers for responses built outside the middleware stack."""
    origin = request.headers.get("origin", "")
    ok = origin in _allowed_origins or (
        not _is_prod and re.match(r"https?://(localhost|127\.0\.0\.1)(:\d+)?$", origin))
    if not ok:
        return {}
    return {"Access-Control-Allow-Origin": origin, "Access-Control-Allow-Credentials": "true"}


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    """Return JSON 500s with CORS headers so the browser surfaces a real HTTP
    error instead of an opaque 'failed to fetch'. The generic Exception handler
    runs outside CORSMiddleware, hence the manual headers."""
    logger.error(f"unhandled error on {request.method} {request.url.path}: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error. Check backend logs for the traceback."},
        headers=_cors_headers_for(request),
    )


@app.get("/")
def read_root():
    return {
        "status": "MarketFlux API is running", 
        "message": "Backend is active. Please use the frontend application at http://localhost:3000 to interact with MarketFlux."
    }

api_router = APIRouter(prefix="/api")

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


# ===== Models =====
class UserRegister(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=8, max_length=128)
    name: str = Field(min_length=1, max_length=100)

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        v = v.strip().lower()
        if not re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', v):
            raise ValueError("Invalid email address")
        return v

class UserLogin(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        v = v.strip().lower()
        if not re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', v):
            raise ValueError("Invalid email address")
        return v

class ChatMessage(BaseModel):
    message: str
    session_id: Optional[str] = None
    context: Optional[str] = None
    ticker: Optional[str] = None

class ScreenerQuery(BaseModel):
    query: str

class PortfolioHolding(BaseModel):
    ticker: str
    shares: float
    avg_price: float

class PortfolioData(BaseModel):
    holdings: List[PortfolioHolding]

class StreamCreate(BaseModel):
    name: str
    filters: Dict

class WatchlistAdd(BaseModel):
    ticker: str


# ===== Auth Helpers =====
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()

def verify_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode(), hashed.encode())

def create_jwt_token(user_id: str) -> str:
    payload = {
        "user_id": user_id,
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

async def get_current_user(request: Request) -> Optional[Dict]:
    session_token = request.cookies.get("session_token")
    if not session_token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            session_token = auth_header[7:]
    if not session_token:
        return None

    # 1. Try Supabase Auth (primary for new users)
    if _supabase_auth_enabled:
        supabase_user = await _verify_supabase_token(session_token)
        if supabase_user:
            return supabase_user

    # 2. Try legacy JWT (existing users)
    try:
        payload = jwt.decode(session_token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user = await db.users.find_one({"user_id": payload["user_id"]}, {"_id": 0})
        return user
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        pass

    # 3. Try session-based auth (legacy)
    session = await db.user_sessions.find_one({"session_token": session_token}, {"_id": 0})
    if session:
        expires_at = session.get("expires_at")
        if isinstance(expires_at, str):
            expires_at = datetime.fromisoformat(expires_at)
        if expires_at:
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at < datetime.now(timezone.utc):
                return None
        user = await db.users.find_one({"user_id": session["user_id"]}, {"_id": 0})
        return user

    return None


async def _verify_supabase_token(token: str) -> Optional[Dict]:
    """Verify a Supabase access token and return a user dict.

    On first login via Supabase Auth, auto-provisions a user record in Mongo
    for backward compat with existing code that reads from db.users.
    """
    try:
        from vnext.supabase_client import get_service_client, get_client
        # Prefer the service client; fall back to the anon client — auth.get_user
        # validates the JWT server-side either way.
        client = get_service_client() or get_client()
        if not client:
            return None

        import asyncio as _aio
        user_response = await _aio.to_thread(client.auth.get_user, token)
        if not user_response or not user_response.user:
            return None

        su = user_response.user
        user_id = str(su.id)
        email = su.email or ""
        name = (su.user_metadata or {}).get("full_name", email.split("@")[0])

        # Ensure user exists in Mongo (backward compat)
        existing = await db.users.find_one({"user_id": user_id}, {"_id": 0})
        if not existing:
            existing = {
                "user_id": user_id,
                "email": email,
                "name": name,
                "auth_type": "supabase",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            await db.users.update_one(
                {"user_id": user_id},
                {"$setOnInsert": existing},
                upsert=True,
            )

        return {
            "user_id": user_id,
            "email": email,
            "name": name,
            "auth_type": "supabase",
        }
    except Exception as exc:
        logger.debug(f"Supabase token verification failed: {exc}")
        return None

async def check_and_increment_ai_usage(request: Request) -> bool:
    user = await get_current_user(request)
    if user:
        return True
    try:
        return await _check_and_increment_ai_usage_anon(request)
    except Exception as exc:
        # Rate limiting is a cost guardrail, not a security boundary — when the
        # legacy Mongo store is unreachable, fail open instead of 500ing chat.
        logger.warning(f"AI usage rate-limit check skipped, Mongo unreachable: {exc}")
        return True


async def _check_and_increment_ai_usage_anon(request: Request) -> bool:
    client_ip = request.client.host if request.client else "unknown"
    now_utc = datetime.now(timezone.utc)
    current_minute = now_utc.strftime("%Y%m%d%H%M")
    
    # 1. Per-minute limit
    minute_key = f"{client_ip}_min_{current_minute}"
    minute_doc = await db.ai_usage.find_one_and_update(
        {"ip": minute_key},
        {
            "$inc": {"count": 1},
            "$setOnInsert": {"date": now_utc.replace(tzinfo=None), "type": "per_minute"}
        },
        upsert=True,
        return_document=True
    )
    if minute_doc and minute_doc.get("count", 0) > 30:
        return False

    # 2. Daily limit — key includes today's date so the counter resets each day
    current_day = now_utc.strftime("%Y-%m-%d")
    daily_key = f"{client_ip}_day_{current_day}"
    daily_doc = await db.ai_usage.find_one_and_update(
        {"ip": daily_key},
        {
            "$inc": {"count": 1},
            "$set": {"last_used": now_utc.isoformat()},
            "$setOnInsert": {"date": now_utc.replace(tzinfo=None), "type": "daily"}
        },
        upsert=True,
        return_document=True
    )
    if daily_doc and daily_doc.get("count", 0) > 50:
        return False

    return True


# ===== Auth Routes =====
@api_router.post("/auth/register")
async def register(data: UserRegister, response: Response):
    existing = await db.users.find_one({"email": data.email}, {"_id": 0})
    if existing:
        raise HTTPException(400, "Email already registered")

    user_id = f"user_{uuid.uuid4().hex}"  # Full 128-bit UUID for maximum entropy
    user_doc = {
        "user_id": user_id,
        "email": data.email,
        "name": data.name,
        "password_hash": hash_password(data.password),
        "auth_type": "jwt",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await db.users.insert_one(user_doc)

    token = create_jwt_token(user_id)
    response.set_cookie("session_token", token, httponly=True, secure=True, samesite="none", path="/", max_age=7*24*3600)
    return {"token": token, "user": {"user_id": user_id, "email": data.email, "name": data.name}}

@api_router.post("/auth/login")
async def login(data: UserLogin, response: Response, request: Request):
    # Brute-force protection: 5 failed attempts per IP per minute
    client_ip = request.client.host if request.client else "unknown"
    fail_key = f"login_fail:{client_ip}:{data.email}"
    fail_doc = await db.auth_rate_limit.find_one({"key": fail_key}, {"_id": 0})
    if fail_doc and fail_doc.get("count", 0) >= 5:
        last_attempt = fail_doc.get("last_attempt")
        if isinstance(last_attempt, str):
            last_attempt = datetime.fromisoformat(last_attempt)
        if last_attempt and last_attempt.tzinfo is None:
            last_attempt = last_attempt.replace(tzinfo=timezone.utc)
        if last_attempt and (datetime.now(timezone.utc) - last_attempt) < timedelta(minutes=1):
            raise HTTPException(429, "Too many failed login attempts. Please wait 1 minute.")

    user = await db.users.find_one({"email": data.email}, {"_id": 0})
    if not user or not user.get("password_hash") or not verify_password(data.password, user["password_hash"]):
        # Record failed attempt (consistent path regardless of email existence — prevents enumeration)
        await db.auth_rate_limit.update_one(
            {"key": fail_key},
            {"$inc": {"count": 1}, "$set": {"last_attempt": datetime.now(timezone.utc).isoformat()}},
            upsert=True,
        )
        raise HTTPException(401, "Invalid credentials")

    # Clear failed attempts on success
    await db.auth_rate_limit.delete_one({"key": fail_key})

    token = create_jwt_token(user["user_id"])
    response.set_cookie("session_token", token, httponly=True, secure=True, samesite="none", path="/", max_age=7*24*3600)
    return {"token": token, "user": {"user_id": user["user_id"], "email": user["email"], "name": user["name"], "picture": user.get("picture", "")}}

@api_router.post("/auth/google-session")
async def google_session(request: Request, response: Response):
    body = await request.json()
    session_id = body.get("session_id")
    if not session_id:
        raise HTTPException(400, "session_id required")

    # REMINDER: DO NOT HARDCODE THE URL, OR ADD ANY FALLBACKS OR REDIRECT URLS, THIS BREAKS THE AUTH
    async with httpx.AsyncClient() as http_client:
        resp = await http_client.get(
            "https://demobackend.emergentagent.com/auth/v1/env/oauth/session-data",
            headers={"X-Session-ID": session_id}
        )
        if resp.status_code != 200:
            raise HTTPException(401, "Invalid session")
        google_data = resp.json()

    email = google_data["email"]
    user = await db.users.find_one({"email": email}, {"_id": 0})

    if not user:
        user_id = f"user_{uuid.uuid4().hex}"  # Full 128-bit UUID
        user = {
            "user_id": user_id,
            "email": email,
            "name": google_data.get("name", ""),
            "picture": google_data.get("picture", ""),
            "auth_type": "google",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        await db.users.insert_one(user)
    else:
        user_id = user["user_id"]

    session_token = google_data.get("session_token", str(uuid.uuid4()))
    await db.user_sessions.insert_one({
        "user_id": user_id,
        "session_token": session_token,
        "expires_at": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
        "created_at": datetime.now(timezone.utc).isoformat(),
    })

    response.set_cookie("session_token", session_token, httponly=True, secure=True, samesite="none", path="/", max_age=7*24*3600)
    return {"user": {"user_id": user_id, "email": email, "name": user.get("name", ""), "picture": user.get("picture", "")}, "token": session_token}

@api_router.get("/auth/me")
async def get_me(request: Request):
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Not authenticated")
    return {"user_id": user["user_id"], "email": user["email"], "name": user.get("name", ""), "picture": user.get("picture", "")}

@api_router.post("/auth/logout")
async def logout(request: Request, response: Response):
    session_token = request.cookies.get("session_token")
    if session_token:
        await db.user_sessions.delete_one({"session_token": session_token})
    response.delete_cookie("session_token", path="/")
    return {"message": "Logged out"}


# ===== Market Routes =====
def is_market_open() -> bool:
    from datetime import datetime
    import pytz
    et = pytz.timezone("America/New_York")
    now = datetime.now(et)
    if now.weekday() >= 5:  # Saturday/Sunday
        return False
    market_open = now.replace(hour=9, minute=30, second=0, microsecond=0)
    market_close = now.replace(hour=16, minute=0, second=0, microsecond=0)
    return market_open <= now <= market_close

@api_router.get("/market/overview")
async def market_overview(response: Response):
    cache_key = "market_overview"
    stale_key = "market_overview:stale"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        # Since is_market_open relies on time, recalculate it
        cached["is_market_open"] = is_market_open()
        if "as_of" not in cached:
            cached["as_of"] = datetime.now(timezone.utc).isoformat()
        return cached
    try:
        # Hard timeout: yfinance can hang for 20s+ on a dead network. Never
        # block the request on a cold fetch; serve stale data instead.
        data = await asyncio.wait_for(get_market_overview(), timeout=12.0)
        result = {"indices": data, "is_market_open": is_market_open(), "as_of": datetime.now(timezone.utc).isoformat()}
        redis_cache_set(cache_key, result, ttl=30)
        redis_cache_set(stale_key, result, ttl=3600)  # 1h stale fallback
        response.headers["X-Cache"] = "MISS"
        return result
    except asyncio.TimeoutError:
        logger.warning("market/overview fetch timed out after 12s — serving stale/fallback")
    except Exception as e:
        logger.error(f"Market overview error: {e}")
    stale = redis_cache_get(stale_key)
    if stale:
        response.headers["X-Cache"] = "STALE"
        stale["is_market_open"] = is_market_open()
        if "as_of" not in stale:
            stale["as_of"] = datetime.now(timezone.utc).isoformat()
        return stale
    return {"indices": {}, "is_market_open": is_market_open(), "as_of": datetime.now(timezone.utc).isoformat(), "stale": True}

@api_router.get("/market/movers")
async def market_movers():
    try:
        data = await get_top_movers()
        return data
    except Exception as e:
        logger.error(f"Top movers error: {e}")
        return {"gainers": [], "losers": []}

@api_router.get("/market/heatmap")
async def market_heatmap():
    try:
        data = await get_heatmap_data()
        return data
    except Exception as e:
        logger.error(f"Market heatmap error: {e}")
        return {}

@api_router.get("/market/stock/{ticker}")
async def stock_detail(ticker: str, response: Response):
    ticker = validate_ticker(ticker)
    cache_key = f"stock:{ticker}"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        return cached
    try:
        info = await get_stock_info(ticker)
        redis_cache_set(cache_key, info, ttl=60)
        response.headers["X-Cache"] = "MISS"
        return info
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(404, f"Stock {ticker} not found")

# Whitelist valid period/interval values to prevent abuse
_VALID_PERIODS = {"1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"}
_VALID_INTERVALS = {"1m", "2m", "5m", "15m", "30m", "60m", "90m", "1h", "1d", "5d", "1wk", "1mo", "3mo"}

@api_router.get("/market/chart/{ticker}")
async def stock_chart(ticker: str, period: str = "1mo", interval: str = "1d"):
    ticker = validate_ticker(ticker)
    if period not in _VALID_PERIODS:
        raise HTTPException(422, f"Invalid period. Must be one of: {', '.join(sorted(_VALID_PERIODS))}")
    if interval not in _VALID_INTERVALS:
        raise HTTPException(422, f"Invalid interval. Must be one of: {', '.join(sorted(_VALID_INTERVALS))}")
    try:
        data = await get_stock_chart(ticker, period, interval)
        return {"data": data}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(404, "Chart data not found")

@api_router.get("/market/stock/{ticker}/rich")
async def stock_rich(ticker: str, response: Response):
    """Get comprehensive stock data with fundamentals, dividends, and analysis."""
    ticker = validate_ticker(ticker)
    cache_key = f"stock_rich:{ticker}"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        return cached
    try:
        stock_data, analysis = await asyncio.gather(
            get_rich_stock_data(ticker),
            get_price_analysis(ticker, 90)
        )
        stock_data["recent_moves"] = analysis.get("significant_daily_moves", [])
        stock_data["multi_day_moves"] = analysis.get("multi_day_moves", [])
        stock_data["max_drawdown_pct"] = analysis.get("max_drawdown_pct", 0)
        stock_data["period_high"] = analysis.get("period_high", 0)
        stock_data["period_low"] = analysis.get("period_low", 0)
        stock_data["current_vs_high_pct"] = analysis.get("current_vs_high_pct", 0)
        stock_data = sanitize_for_json(stock_data)
        redis_cache_set(cache_key, stock_data, ttl=60)
        response.headers["X-Cache"] = "MISS"
        return stock_data
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Rich stock error for {ticker}: {e}", exc_info=True)
        raise HTTPException(500, f"Error processing request for {ticker}")

@api_router.get("/market/stock/{ticker}/analysis")
async def stock_analysis(ticker: str, days: int = 90):
    """Get price move analysis for a ticker."""
    ticker = validate_ticker(ticker)
    if days < 1 or days > 365:
        raise HTTPException(422, "days must be between 1 and 365")
    try:
        analysis = await get_price_analysis(ticker, days)
        return analysis
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(404, "Analysis not found")

@api_router.get("/market/search")
async def search_market(q: str = ""):
    if not q or len(q) < 1:
        return {"results": []}
    results = await search_tickers(q)
    return {"results": results}


@api_router.get("/search-stocks")
async def search_stocks_endpoint(q: str = ""):
    """Global search endpoint for stock autocomplete."""
    if not q or len(q) < 1:
        return {"results": []}
    results = await search_all_stocks(q)
    return {"results": results}


# ===== News Routes =====
@api_router.get("/news/feed")
async def news_feed(
    request: Request,
    keyword: str = "",
    ticker: str = "",
    sentiment: str = "",
    category: str = "",
    page: int = 1,
    limit: int = 20,
    watchlist: bool = False,
):
    # --- Input validation & sanitization ---
    page = max(1, page)
    limit = max(1, min(limit, 100))  # Cap at 100 to prevent memory exhaustion (M2)

    query = {}
    if keyword:
        # Escape regex special chars to prevent ReDoS attacks (C2)
        keyword_safe = re.escape(keyword[:200])
        query["$or"] = [
            {"title": {"$regex": keyword_safe, "$options": "i"}},
            {"summary": {"$regex": keyword_safe, "$options": "i"}},
        ]
        
    if watchlist:
        user = await get_current_user(request)
        if not user:
            raise HTTPException(401, "Login required to view watchlist news")
        wl = await db.watchlists.find_one({"user_id": user["user_id"]}, {"_id": 0})
        if wl and wl.get("tickers"):
            query["tickers"] = {"$in": wl["tickers"]}
        else:
            # Empty watchlist means no news matches
            return {"articles": [], "total": 0, "page": page, "has_more": False}
    elif ticker:
        query["tickers"] = {"$in": [ticker.upper()]}
        
    if sentiment:
        query["sentiment"] = sentiment
    if category:
        query["category"] = category
    
    include_duplicates = request.query_params.get("include_duplicates", "false").lower() == "true"
    if not include_duplicates:
        query["is_duplicate"] = {"$ne": True}

    skip = (page - 1) * limit
    articles = await db.news_articles.find(query, {"_id": 0}).sort("published_at", -1).skip(skip).limit(limit).to_list(limit)
    total = await db.news_articles.count_documents(query)

    return {"articles": articles, "total": total, "page": page, "has_more": total > page * limit}

@api_router.get("/news/ticker/{ticker}")
async def ticker_news(ticker: str, response: Response):
    ticker = validate_ticker(ticker)
    cache_key = f"news:{ticker}"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        return cached

    db_articles = await db.news_articles.find(
        {"tickers": {"$in": [ticker]}}, {"_id": 0}
    ).sort("published_at", -1).limit(20).to_list(20)

    yf_articles = await get_ticker_news(ticker.upper())

    seen_ids = {a["article_id"] for a in db_articles}
    for article in yf_articles:
        if article["article_id"] not in seen_ids:
            db_articles.append(article)

    db_articles.sort(key=lambda x: x.get("published_at", ""), reverse=True)
    result = {"articles": db_articles[:30]}
    redis_cache_set(cache_key, result, ttl=300)
    response.headers["X-Cache"] = "MISS"
    return result

@api_router.get("/intelligence/explain/{ticker}")
async def explain_ticker_move(ticker: str, response: Response):
    """'Why is this moving?' — live quote + recent headlines distilled into a
    grounded two-sentence explanation, with the sources returned alongside so
    the answer is never a black box. Cached 10 minutes per ticker."""
    ticker = validate_ticker(ticker)
    cache_key = f"explain:{ticker}"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        return cached

    from ai_service import _fetch_yf_info_sync, get_gemini_model, GEMINI_FLASH

    info = await asyncio.to_thread(_fetch_yf_info_sync, ticker)
    price = info.get("currentPrice") or info.get("regularMarketPrice")
    prev = info.get("previousClose")
    change_pct = round(((price - prev) / prev) * 100, 2) if price and prev else None

    try:
        articles = (await get_ticker_news(ticker)) or []
    except Exception:
        articles = []
    headlines = [
        {"title": a.get("title", ""),
         "source": a.get("source") or a.get("publisher") or "",
         "url": a.get("url") or a.get("link") or ""}
        for a in articles[:6] if a.get("title")
    ]

    direction = "flat" if not change_pct else ("up" if change_pct > 0 else "down")
    news_block = "\n".join(f"- {h['title']} ({h['source']})" for h in headlines) \
        or "(no recent headlines found)"
    prompt = (
        f"{ticker} is {direction} {abs(change_pct or 0):.2f}% today "
        f"(price {price}, previous close {prev}).\n"
        f"Recent headlines:\n{news_block}\n\n"
        "In at most two sentences, explain the most likely driver of today's move, "
        "grounded ONLY in the headlines and data above. If the headlines don't "
        "explain it, say the move looks like broad market/sector action rather than "
        "company news. No investment advice, no hedging boilerplate."
    )

    explanation = ""
    try:
        model = get_gemini_model(GEMINI_FLASH)
        resp = await asyncio.to_thread(model.generate_content, prompt)
        explanation = (getattr(resp, "text", "") or "").strip()
    except Exception as exc:
        logger.warning(f"explain/{ticker} LLM call failed: {exc}")
    if not explanation:
        explanation = "No AI read available right now — the latest headlines are below."

    result = {
        "ticker": ticker,
        "price": price,
        "change_percent": change_pct,
        "explanation": explanation,
        "sources": headlines[:3],
        "as_of": datetime.now(timezone.utc).isoformat(),
    }
    redis_cache_set(cache_key, result, ttl=600)
    response.headers["X-Cache"] = "MISS"
    return result


@api_router.post("/news/refresh")
async def refresh_news(request: Request, background_tasks: BackgroundTasks):
    # C3: Require authentication — prevents unauthenticated abuse of external API quotas
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Authentication required to trigger news refresh")
    background_tasks.add_task(fetch_and_store_news)
    return {"message": "News refresh started"}


# ===== Sentiment Routes =====
from market_data import cache_get_async, cache_set_async

@api_router.get("/sentiment/mood")
async def market_mood():
    """Returns the CNN Fear & Greed Index mapped to Bearish/Neutral/Bullish"""
    cache_key = "market_mood_fng"
    cached_mood = await cache_get_async(cache_key)
    if cached_mood:
        return cached_mood

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get("https://api.alternative.me/fng/")
            data = response.json()
            
            if data and "data" in data and len(data["data"]) > 0:
                fng_value = int(data["data"][0]["value"])
                
                # Map CNN Fear & Greed (0-100) to our widgets (Bearish/Neutral/Bullish)
                if fng_value <= 40:
                    dominant = "bearish"
                elif fng_value <= 60:
                    dominant = "neutral"
                else:
                    dominant = "bullish"
                
                mood = {
                    "bullish": fng_value if dominant == "bullish" else (100 - fng_value) // 2,
                    "bearish": (100 - fng_value) if dominant == "bearish" else (100 - fng_value) // 2,
                    "neutral": 50 if dominant == "neutral" else 20,
                    "total": 100,
                    "fng_index": fng_value,
                    "dominant": dominant
                }
                
                # Cache for 1 hour
                await cache_set_async(cache_key, mood, expire=3600)
                return mood
                
    except Exception as e:
        logger.error(f"Failed to fetch Fear & Greed, returning fallback mood: {e}")
        
    # Safe Fallback if API is down
    fallback_mood = {"bullish": 33, "bearish": 33, "neutral": 34, "total": 100, "fng_index": 50, "dominant": "neutral"}
    return fallback_mood

@api_router.get("/sentiment/ticker/{ticker}")
async def ticker_sentiment(ticker: str):
    ticker = validate_ticker(ticker)
    articles = await db.news_articles.find(
        {"tickers": {"$in": [ticker]}, "sentiment": {"$ne": None}},
        {"_id": 0, "title": 1, "sentiment": 1, "sentiment_score": 1, "published_at": 1}
    ).sort("published_at", -1).limit(50).to_list(50)
    return {"ticker": ticker, "sentiment_data": articles}


# ===== AI Routes =====
@api_router.post("/ai/chat")
async def ai_chat_endpoint(data: ChatMessage, request: Request):
    if len(data.message) > 2000:
        raise HTTPException(400, "Message exceeds 2000 characters limit")
    data.message = ''.join(c for c in data.message if c.isprintable())

    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached. Please login for unlimited access.")

    # Build stock context if ticker provided
    stock_context = None
    if data.ticker:
        try:
            ticker_sym = data.ticker.upper()  # localise so type-checker knows it's str
            stock_data, analysis = await asyncio.gather(
                get_rich_stock_data(ticker_sym),
                get_price_analysis(ticker_sym, 90)
            )
            stock_data["recent_moves"] = analysis.get("significant_daily_moves", [])
            stock_data["multi_day_moves"] = analysis.get("multi_day_moves", [])
            stock_data["max_drawdown_pct"] = analysis.get("max_drawdown_pct", 0)

            # Fetch recent news for context — escape ticker to prevent ReDoS
            ticker_re = re.escape(ticker_sym)
            db_news = await db.news_articles.find(
                {"$or": [
                    {"tickers": {"$in": [ticker_sym]}},
                    {"title": {"$regex": ticker_re, "$options": "i"}}
                ]},
                {"_id": 0, "title": 1, "source": 1, "published_at": 1, "sentiment": 1}
            ).sort("published_at", -1).limit(10).to_list(10)
            stock_data["news"] = db_news

            stock_context = stock_data
        except Exception as e:
            logger.error(f"Context build error: {e}")

    user = await get_current_user(request)
    # H4: Hash raw IP before storing — IP addresses are PII under GDPR/CCPA
    _raw_ip = request.client.host if request.client else "unknown"
    user_id_for_db = user["user_id"] if user else _hash_ip(_raw_ip)
    sess_id = data.session_id or str(uuid.uuid4())
    
    # Fetch history
    history = await db.chat_messages.find({"user_id": user_id_for_db, "session_id": sess_id}).sort("created_at", -1).limit(10).to_list(10)
    history.reverse()

    response_text = await ai_chat(
        data.message,
        sess_id,
        db,
        data.context or "",
        stock_context=stock_context,
        history=history
    )

    await db.chat_messages.insert_one({
        "user_id": user_id_for_db,
        "session_id": sess_id,
        "message": data.message,
        "response": response_text,
        "created_at": datetime.now(timezone.utc),
    })

    return {"response": response_text}

@api_router.post("/ai/chat/stream")
async def ai_chat_stream_endpoint(data: ChatMessage, request: Request):
    if len(data.message) > 2000:
        raise HTTPException(400, "Message exceeds 2000 characters limit")
    data.message = ''.join(c for c in data.message if c.isprintable())

    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached. Please login for unlimited access.")

    user = await get_current_user(request)
    _raw_ip = request.client.host if request.client else "unknown"
    user_id_for_db = user["user_id"] if user else _hash_ip(_raw_ip)
    sess_id = data.session_id or str(uuid.uuid4())
    
    history = await db.chat_messages.find({"user_id": user_id_for_db, "session_id": sess_id}).sort("created_at", -1).limit(10).to_list(10)
    history.reverse()

    return StreamingResponse(
        run_agent_pipeline(
            message=data.message,
            ticker=data.ticker,
            history=history,
            db=db,
            user_id=user_id_for_db,
            session_id=sess_id,
            context=data.context or "",
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        }
    )

@api_router.get("/ai/screen/history")
async def ai_screen_history(request: Request):
    user = await get_current_user(request)
    _raw_ip = request.client.host if request.client else "unknown"
    user_id_for_db = user["user_id"] if user else _hash_ip(_raw_ip)
    history = await db.screener_history.find(
        {"user_id": user_id_for_db}, 
        {"_id": 0}
    ).sort("created_at", -1).limit(5).to_list(5)
    return {"history": history}

@api_router.post("/ai/screen")
async def ai_screen_endpoint(data: ScreenerQuery, request: Request):
    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached. Please login for unlimited access.")

    filters = await ai_screen_stocks(data.query)
    stocks = await filter_stocks_from_universe(filters)
    summary = await generate_screener_summary(data.query, stocks, filters)

    suggestion = None
    if len(stocks) > 50:
        suggestion = "Too many results? Try adding criteria like 'revenue growth over 20%' or 'dividend yield above 2%'"
    elif len(stocks) == 0:
        suggestion = "No results found. The most restrictive filter was likely your market cap or P/E bounds. Try relaxing it."

    user = await get_current_user(request)
    _raw_ip = request.client.host if request.client else "unknown"
    user_id_for_db = user["user_id"] if user else _hash_ip(_raw_ip)
    
    await db.screener_history.insert_one({
        "user_id": user_id_for_db,
        "query": data.query,
        "result_count": len(stocks),
        "created_at": datetime.now(timezone.utc).isoformat()
    })

    finviz_dict = filters.get("finviz_filters_dict") or filters.get("filters_dict") or {}
    custom_dict = filters.get("custom_filters") or {}
    
    applied = []
    for k, v in finviz_dict.items():
        if k not in ["Sector", "Market Cap."]:
            applied.append(f"{k}: {v}")
    for k, v in custom_dict.items():
        applied.append(f"Custom {k.replace('_', ' ')}: {v}")
            
    return {
        "query": data.query,
        "interpreted_as": {
            "sector": finviz_dict.get("Sector", "All"),
            "market_cap_range": finviz_dict.get("Market Cap.", "Any"),
            "filters_applied": applied,
            "filters_excluded": []
        },
        "stocks": stocks,
        "result_count": len(stocks),
        "summary": summary,
        "suggestion": suggestion
    }

@api_router.get("/ai/usage")
async def ai_usage(request: Request):
    user = await get_current_user(request)
    if user:
        return {"remaining": -1, "unlimited": True}
    client_ip = request.client.host if request.client else "unknown"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    daily_key = f"{client_ip}_day_{today}"
    usage = await db.ai_usage.find_one({"ip": daily_key}, {"_id": 0})
    count = usage.get("count", 0) if usage else 0
    return {"remaining": max(0, 50 - count), "unlimited": False}

@api_router.post("/ai/summarize")
async def ai_summarize(request: Request):
    body = await request.json()
    title = body.get("title", "")
    content = body.get("content", "")
    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached.")
    summary = await generate_summary(title, content)
    return {"summary": summary}


# ===== Portfolio Routes =====
@api_router.get("/portfolio")
async def get_portfolio(request: Request):
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Login required for portfolio")
    portfolio = await db.portfolios.find_one({"user_id": user["user_id"]}, {"_id": 0})
    return portfolio or {"user_id": user["user_id"], "holdings": []}

@api_router.post("/portfolio")
async def save_portfolio(data: PortfolioData, request: Request):
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Login required")
    for h in data.holdings:
        validate_ticker(h.ticker)
    holdings = [h.model_dump() for h in data.holdings]
    await db.portfolios.update_one(
        {"user_id": user["user_id"]},
        {"$set": {"user_id": user["user_id"], "holdings": holdings, "updated_at": datetime.now(timezone.utc).isoformat()}},
        upsert=True,
    )
    return {"message": "Portfolio saved", "holdings": holdings}

@api_router.post("/portfolio/rebalance")
async def rebalance_portfolio_endpoint(data: PortfolioData, request: Request):
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Login required for portfolio analysis")

    market_data = {}
    for holding in data.holdings:
        try:
            info = await get_stock_info(holding.ticker)
            market_data[holding.ticker] = info
        except Exception:
            pass

    portfolio_info = {
        "holdings": [
            {
                "ticker": h.ticker,
                "shares": h.shares,
                "avg_price": h.avg_price,
                "current_price": market_data.get(h.ticker, {}).get("price", 0),
                "current_value": market_data.get(h.ticker, {}).get("price", 0) * h.shares,
                "sector": market_data.get(h.ticker, {}).get("sector", "Unknown"),
            }
            for h in data.holdings
        ]
    }

    analysis = await rebalance_portfolio(portfolio_info, market_data)
    return {"analysis": analysis, "market_data": market_data}

@api_router.get("/portfolio-prices")
async def portfolio_prices(tickers: str = "", response: Response = None):
    """Batch fetch current prices for portfolio tickers."""
    if not tickers:
        return {}
    ticker_list = [t.strip().upper() for t in tickers.split(",") if t.strip()]
    if not ticker_list:
        return {}

    # Validate tickers
    for t in ticker_list:
        validate_ticker(t)

    sorted_key = ",".join(sorted(ticker_list))
    cache_key = f"portfolio_prices:{sorted_key}"
    cached = redis_cache_get(cache_key)
    if cached:
        if response:
            response.headers["X-Cache"] = "HIT"
        return cached

    async def _fetch_price(t):
        try:
            info = await get_stock_info(t)
            return t, {
                "price": info.get("price", 0),
                "change": info.get("change", 0),
                "change_percent": info.get("change_percent", 0),
            }
        except Exception:
            return t, {"price": 0, "change": 0, "change_percent": 0}

    results = await asyncio.gather(*[_fetch_price(t) for t in ticker_list])
    prices = dict(results)

    redis_cache_set(cache_key, prices, ttl=60)
    if response:
        response.headers["X-Cache"] = "MISS"
    return prices


@api_router.get("/stock-digest/{ticker}")
async def stock_digest(ticker: str, request: Request, refresh: bool = False, response: Response = None):
    """Generate an AI stock digest (Robinhood Cortex style)."""
    ticker = validate_ticker(ticker)
    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached.")
    cache_key = f"digest:{ticker}"

    if not refresh:
        cached = redis_cache_get(cache_key)
        if cached:
            if response:
                response.headers["X-Cache"] = "HIT"
            return cached

    try:
        # Gather data for the digest concurrently
        stock_data, news_articles = await asyncio.gather(
            get_rich_stock_data(ticker),
            get_ticker_news(ticker)
        )
        headlines = [a.get("title", "") for a in news_articles[:5]]

        price = stock_data.get("price", 0)
        change_pct = stock_data.get("change_percent", 0)
        rec_key = stock_data.get("recommendation_key", "N/A")
        target_mean = stock_data.get("target_mean_price", "N/A")
        target_high = stock_data.get("target_high_price", "N/A")
        target_low = stock_data.get("target_low_price", "N/A")
        num_analysts = stock_data.get("number_of_analyst_opinions", "N/A")

        prompt = f"""You are a financial analyst. Given the following data for {ticker}, write a 3-paragraph stock digest like a professional research note.
Paragraph 1: What is happening with the stock today and why (price movement + news context).
Paragraph 2: What analysts are saying (consensus rating + price targets).
Paragraph 3: Key risks and opportunities to watch.
Keep it under 200 words total. Be direct and data-driven.

Data:
- Current Price: ${price}
- Daily Change: {change_pct}%
- Analyst Consensus: {rec_key}
- Price Targets: Low ${target_low}, Mean ${target_mean}, High ${target_high}
- Number of Analysts: {num_analysts}
- Recent Headlines: {'; '.join(headlines) if headlines else 'No recent news'}
"""

        model = get_gemini_model()
        ai_response = model.generate_content(prompt)
        digest_text = ai_response.text

        result = {
            "digest": digest_text,
            "ticker": ticker,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "price": price,
            "change_percent": change_pct,
        }

        redis_cache_set(cache_key, result, ttl=900)
        if response:
            response.headers["X-Cache"] = "MISS"
        return result

    except Exception as e:
        logger.error(f"Stock digest error for {ticker}: {e}")
        return {
            "digest": f"Unable to generate digest for {ticker} at this time. Please try again later.",
            "ticker": ticker,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "error": True,
        }


@api_router.post("/parse-portfolio-image")
async def parse_portfolio_image(file: UploadFile = File(...)):
    if file.content_type not in ("image/png", "image/jpeg", "image/jpg", "image/webp"):
        raise HTTPException(400, "Only PNG, JPEG, and WebP images are supported")
    contents = await file.read()
    if len(contents) > 5 * 1024 * 1024:
        raise HTTPException(413, "Image must be under 5MB")

    import base64
    import json
    try:
        b64_image = base64.b64encode(contents).decode("utf-8")
        mime_type = file.content_type  # e.g. "image/png"

        model = get_gemini_model()
        response = model.generate_content([
            {
                "mime_type": mime_type,
                "data": b64_image
            },
            'Look at this portfolio screenshot. Extract all stock holdings you can see. Return ONLY a valid JSON array with no explanation, no markdown, no code blocks, no backticks. Each object must have exactly these keys: ticker (string), shares (number), avgPrice (number, use 0 if not visible). Example: [{"ticker":"AAPL","shares":10,"avgPrice":195.50}]'
        ])
        
        raw = response.text.strip()
        # Strip any markdown code blocks if present
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        raw = raw.strip()
        
        holdings = json.loads(raw)
        return {"success": True, "holdings": holdings}
    except json.JSONDecodeError:
        return {"success": False, "error": "Could not parse holdings from image. Try a clearer screenshot."}
    except Exception as e:
        logger.error(f"Portfolio image parse error: {e}")
        return {"success": False, "error": "Failed to parse portfolio image. Please try a clearer screenshot."}

@api_router.post("/ai/follow-up")
async def ai_follow_up(request: Request):
    """Generate follow-up question suggestions based on conversation context."""
    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached.")
    body = await request.json()
    last_response = body.get("last_response", "")
    topic = body.get("topic", "finance")

    if not last_response:
        return {"questions": []}

    try:
        model = get_gemini_model()

        prompt = f"""Given this conversation context and the last response about {topic}, suggest 3 short follow-up questions a retail investor would ask. Return ONLY a JSON array of 3 strings, no explanation. Example: ["What is the earnings date?", "How does this compare to last year?", "What are the main risks?"]

Last response snippet: {last_response[:500]}"""

        response = model.generate_content(prompt)
        import json as json_mod
        response_text = response.text.strip()
        if response_text.startswith("```"):
            lines = response_text.split("\n")
            response_text = "\n".join(lines[1:-1])
        questions = json_mod.loads(response_text)

        if isinstance(questions, list) and len(questions) >= 3:
            return {"questions": questions[:3]}
        return {"questions": []}

    except Exception as e:
        logger.error(f"Follow-up generation error: {e}")
        return {"questions": []}

@api_router.get("/watchlist")
async def get_watchlist(request: Request):
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Login required")
    watchlist = await db.watchlists.find_one({"user_id": user["user_id"]}, {"_id": 0})
    tickers = (watchlist or {}).get("tickers", [])
    semaphore = asyncio.Semaphore(10)

    async def _safe_stock_info(t):
        async with semaphore:
            try:
                return await get_stock_info(t)
            except Exception:
                return {"symbol": t, "price": 0, "change_percent": 0}

    stocks = await asyncio.gather(*[_safe_stock_info(t) for t in tickers])
    return {"tickers": tickers, "stocks": list(stocks)}

@api_router.post("/watchlist")
async def add_to_watchlist(data: WatchlistAdd, request: Request):
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Login required")
    validated = validate_ticker(data.ticker)
    await db.watchlists.update_one(
        {"user_id": user["user_id"]},
        {"$addToSet": {"tickers": validated}, "$set": {"updated_at": datetime.now(timezone.utc).isoformat()}},
        upsert=True,
    )
    return {"message": f"{validated} added to watchlist"}

@api_router.delete("/watchlist/{ticker}")
async def remove_from_watchlist(ticker: str, request: Request):
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Login required")
    await db.watchlists.update_one(
        {"user_id": user["user_id"]},
        {"$pull": {"tickers": ticker.upper()}},
    )
    return {"message": f"{ticker.upper()} removed from watchlist"}


# ===== Streams Routes =====
@api_router.get("/streams")
async def get_streams(request: Request):
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Login required")
    streams = await db.streams.find({"user_id": user["user_id"]}, {"_id": 0}).to_list(50)
    return {"streams": streams}

@api_router.post("/streams")
async def create_stream(data: StreamCreate, request: Request):
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Login required")
    stream_id = f"stream_{uuid.uuid4().hex[:12]}"
    stream = {
        "stream_id": stream_id,
        "user_id": user["user_id"],
        "name": data.name,
        "filters": data.filters,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await db.streams.insert_one(stream)
    saved = await db.streams.find_one({"stream_id": stream_id}, {"_id": 0})
    return saved

@api_router.delete("/streams/{stream_id}")
async def delete_stream(stream_id: str, request: Request):
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Login required")
    await db.streams.delete_one({"stream_id": stream_id, "user_id": user["user_id"]})
    return {"message": "Stream deleted"}


# ===========================================================================
# ===== Hedge Fund Research Routes (FundOS) =====
# ===========================================================================

class ResearchMemoRequest(BaseModel):
    ticker: str
    force_refresh: bool = False

class RiskAnalysisRequest(BaseModel):
    holdings: List[PortfolioHolding]

class ThematicRequest(BaseModel):
    theme: str

class SignalScanRequest(BaseModel):
    tickers: List[str]


# --- Quantitative Signal Endpoints ---

@api_router.get("/research/signals/{ticker}")
async def get_quant_signals(ticker: str, request: Request, response: Response):
    """Get 20+ quantitative signals for a ticker with composite score."""
    ticker = validate_ticker(ticker)
    cache_key = f"signals:{ticker}"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        return cached

    try:
        from signal_engine import compute_signals
        result = await compute_signals(ticker, db=db)
        redis_cache_set(cache_key, result, ttl=900)  # 15 min cache
        response.headers["X-Cache"] = "MISS"
        return result
    except Exception as e:
        logger.error(f"Signal computation error for {ticker}: {e}", exc_info=True)
        raise HTTPException(500, "Signal computation failed. Please try again.")


@api_router.post("/research/signals/scan")
async def scan_signals(data: SignalScanRequest, request: Request):
    """Batch signal scan across a list of tickers."""
    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached. Please login for unlimited access.")

    tickers = [validate_ticker(t) for t in data.tickers[:20]]  # cap at 20
    try:
        from signal_engine import scan_universe
        results = await scan_universe(tickers, db=db, concurrency=3)
        return {"results": results, "count": len(results)}
    except Exception as e:
        logger.error(f"Signal scan error: {e}", exc_info=True)
        raise HTTPException(500, "Signal scan failed. Please try again.")


# --- Research Memo Endpoints ---

@api_router.post("/research/memo")
async def generate_research_memo(data: ResearchMemoRequest, request: Request):
    """Generate a full Goldman Sachs-style research memo using multi-agent AI."""
    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached. Please login for unlimited access.")

    ticker = validate_ticker(data.ticker)
    cache_key = f"research_memo:{ticker}"

    if not data.force_refresh:
        cached = redis_cache_get(cache_key)
        if cached:
            return cached

    try:
        from multi_agent import run_multi_agent_research
        result = await run_multi_agent_research(ticker, db=db)

        # Cache for 6 hours (fundamentals don't change hourly)
        redis_cache_set(cache_key, result, ttl=21600)

        # Persist to MongoDB for research history
        await db.research_memos.replace_one(
            {"symbol": ticker},
            {**result, "created_at": datetime.now(timezone.utc).isoformat()},
            upsert=True,
        )

        return result
    except Exception as e:
        logger.error(f"Research memo error for {ticker}: {e}", exc_info=True)
        raise HTTPException(500, "Research memo generation failed. Please try again.")


@api_router.get("/research/memo/{ticker}/stream")
async def stream_research_memo(ticker: str, request: Request):
    """Stream a research memo generation with live SSE events."""
    ticker = validate_ticker(ticker)
    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached. Please login for unlimited access.")

    from multi_agent import stream_multi_agent_research
    return StreamingResponse(
        stream_multi_agent_research(ticker, db=db),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@api_router.get("/research/memo/history")
async def get_research_history(request: Request):
    """Get list of previously generated research memos."""
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Login required to view research history")
    memos = await db.research_memos.find(
        {}, {"_id": 0, "symbol": 1, "name": 1, "signal_score": 1, "signal_label": 1, "created_at": 1}
    ).sort("created_at", -1).limit(20).to_list(20)
    return {"memos": memos}


# --- Macro Dashboard Endpoint ---

@api_router.get("/macro/dashboard")
async def macro_dashboard(response: Response):
    """Full macro dashboard: yield curve, VIX regime, sectors, calendar."""
    cache_key = "macro_dashboard"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        return cached

    try:
        from macro_data import get_macro_dashboard
        result = await get_macro_dashboard(db=db)
        redis_cache_set(cache_key, result, ttl=300)  # 5 min cache
        response.headers["X-Cache"] = "MISS"
        return result
    except Exception as e:
        logger.error(f"Macro dashboard error: {e}", exc_info=True)
        raise HTTPException(500, "Macro dashboard failed. Please try again.")


# --- Risk Engine Endpoints ---

@api_router.post("/risk/portfolio")
async def portfolio_risk_analysis(data: RiskAnalysisRequest, request: Request):
    """Comprehensive portfolio risk analysis: beta, correlation, stress tests, VaR."""
    user = await get_current_user(request)
    if not user:
        raise HTTPException(401, "Login required for portfolio risk analysis")

    holdings_dicts = [h.model_dump() for h in data.holdings]

    try:
        from risk_engine import analyze_portfolio_risk
        result = await analyze_portfolio_risk(holdings_dicts, db=db)
        return result
    except Exception as e:
        logger.error(f"Portfolio risk analysis error: {e}", exc_info=True)
        raise HTTPException(500, "Risk analysis failed. Please try again.")


@api_router.get("/risk/stock/{ticker}")
async def stock_risk_profile(ticker: str, response: Response):
    """Single stock risk profile: beta, VaR, drawdown, position sizing."""
    ticker = validate_ticker(ticker)
    cache_key = f"stock_risk:{ticker}"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        return cached

    try:
        from risk_engine import analyze_single_stock_risk
        result = await analyze_single_stock_risk(ticker)
        redis_cache_set(cache_key, result, ttl=3600)  # 1 hr cache
        response.headers["X-Cache"] = "MISS"
        return result
    except Exception as e:
        logger.error(f"Stock risk profile error for {ticker}: {e}", exc_info=True)
        raise HTTPException(500, "Risk profile failed. Please try again.")


# --- Earnings Intelligence Endpoints ---

@api_router.get("/research/earnings/{ticker}")
async def earnings_intelligence(ticker: str, request: Request, response: Response):
    """Earnings intelligence: pre/post analysis, beat rate, surprise probability."""
    ticker = validate_ticker(ticker)
    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached. Please login for unlimited access.")

    cache_key = f"earnings_intel:{ticker}"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        return cached

    try:
        from earnings_intel import get_earnings_intelligence
        result = await get_earnings_intelligence(ticker, db=db)
        redis_cache_set(cache_key, result, ttl=3600)  # 1 hr cache
        response.headers["X-Cache"] = "MISS"
        return result
    except Exception as e:
        logger.error(f"Earnings intelligence error for {ticker}: {e}", exc_info=True)
        raise HTTPException(500, "Earnings intelligence failed. Please try again.")


@api_router.post("/research/earnings/calendar")
async def earnings_calendar(data: SignalScanRequest):
    """Get upcoming earnings dates for a list of tickers."""
    tickers = [validate_ticker(t) for t in data.tickers[:30]]
    try:
        from earnings_intel import get_earnings_calendar
        result = await get_earnings_calendar(tickers)
        return {"calendar": result}
    except Exception as e:
        logger.error(f"Earnings calendar error: {e}", exc_info=True)
        raise HTTPException(500, "Earnings calendar failed. Please try again.")


# --- Idea Generation / Research Ideas Endpoint ---

@api_router.get("/research/ideas")
async def get_research_ideas(request: Request, response: Response):
    """Get today's morning briefing with top ideas, anomalies, and macro context."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    cache_key = f"morning_briefing:{today}"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        return cached

    # Check MongoDB first
    db_briefing = await db.morning_briefings.find_one({"date": today}, {"_id": 0})
    if db_briefing:
        redis_cache_set(cache_key, db_briefing, ttl=1800)
        response.headers["X-Cache"] = "DB_HIT"
        return db_briefing

    # Generate fresh (auth required for full generation)
    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached. Please login for unlimited access.")

    try:
        from nightly_batch import generate_morning_briefing
        result = await generate_morning_briefing(db=db)
        redis_cache_set(cache_key, result, ttl=1800)
        response.headers["X-Cache"] = "GENERATED"
        return result
    except Exception as e:
        logger.error(f"Morning briefing error: {e}", exc_info=True)
        raise HTTPException(500, "Ideas generation failed. Please try again.")


# --- Thematic Research Endpoint ---

@api_router.post("/research/thematic")
async def thematic_research(data: ThematicRequest, request: Request):
    """Thematic research engine: given a theme, score related stocks and produce ideas."""
    can_use = await check_and_increment_ai_usage(request)
    if not can_use:
        raise HTTPException(429, "AI usage limit reached. Please login for unlimited access.")

    if not data.theme or len(data.theme.strip()) < 3:
        raise HTTPException(400, "Theme must be at least 3 characters")

    # Sanitise theme input
    theme = data.theme.strip()[:200]
    theme = ''.join(c for c in theme if c.isprintable())

    cache_key = f"thematic:{hash(theme.lower())}"
    cached = redis_cache_get(cache_key)
    if cached:
        return cached

    try:
        from nightly_batch import run_thematic_research
        result = await run_thematic_research(theme, db=db)
        redis_cache_set(cache_key, result, ttl=3600)
        return result
    except Exception as e:
        logger.error(f"Thematic research error: {e}", exc_info=True)
        raise HTTPException(500, "Thematic research failed. Please try again.")


# --- Anomaly Detection Endpoint ---

@api_router.get("/research/anomalies")
async def market_anomalies(response: Response):
    """Scan top stocks for volume anomalies, breakouts, RSI extremes."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    cache_key = f"anomalies:{today}"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        return cached

    try:
        from nightly_batch import detect_anomalies, SP500_WATCHLIST
        results = await detect_anomalies(SP500_WATCHLIST[:50])
        redis_cache_set(cache_key, {"anomalies": results, "scanned": len(SP500_WATCHLIST[:50])}, ttl=1800)
        response.headers["X-Cache"] = "MISS"
        return {"anomalies": results, "scanned": len(SP500_WATCHLIST[:50])}
    except Exception as e:
        logger.error(f"Anomaly detection error: {e}", exc_info=True)
        raise HTTPException(500, "Anomaly detection failed. Please try again.")


# --- Sector Rotation Endpoint ---

@api_router.get("/research/sector-rotation")
async def sector_rotation(response: Response):
    """Get current sector rotation analysis and phase classification."""
    cache_key = "sector_rotation"
    cached = redis_cache_get(cache_key)
    if cached:
        response.headers["X-Cache"] = "HIT"
        return cached

    try:
        from nightly_batch import analyze_sector_rotation
        result = await analyze_sector_rotation()
        redis_cache_set(cache_key, result, ttl=1800)
        response.headers["X-Cache"] = "MISS"
        return result
    except Exception as e:
        logger.error(f"Sector rotation error: {e}", exc_info=True)
        raise HTTPException(500, "Sector rotation analysis failed. Please try again.")


# ===========================================================================
# ===== End Hedge Fund Research Routes =====
# ===========================================================================


# ===== Background Tasks =====
async def fetch_and_store_news():
    try:
        articles = await fetch_all_feeds()
        stored = await store_articles(db, articles)

        logger.info(f"News refresh: {stored} articles stored")
    except Exception as e:
        logger.error(f"News fetch error: {e}")

async def periodic_news_fetch():
    while True:
        await fetch_and_store_news()
        await asyncio.sleep(600)


async def pilot_expire_sweep():
    """Every 5 minutes, expire any Pilot proposals past their `expires_at`.
    Idempotent and cheap; safe to run forever."""
    from vnext.pilot.trade_proposals import expire_overdue_proposals

    while True:
        try:
            await expire_overdue_proposals(db)
        except Exception as exc:
            logger.warning(f"pilot_expire_sweep: {exc}")
        await asyncio.sleep(300)


async def pilot_nightly_reflection_loop():
    """Once per UTC day around 22:00 UTC (just past US market close),
    generate journal entries + thesis drift flags for every personality.
    Wakes every 30 minutes and checks whether today's batch has already run.
    Safe under restart: the journal upsert is keyed by date."""
    from vnext.pilot.reflection import run_nightly_reflection

    last_ran_date: str | None = None
    while True:
        try:
            now = datetime.now(timezone.utc)
            today_iso = now.date().isoformat()
            # Window: 22:00–23:59 UTC (post-US-close). Run once per day.
            if now.hour >= 22 and last_ran_date != today_iso:
                logger.info("Pilot nightly reflection: starting for %s", today_iso)
                result = await run_nightly_reflection(db)
                logger.info("Pilot nightly reflection: done — %s", result)
                last_ran_date = today_iso
        except Exception as exc:
            logger.warning(f"pilot_nightly_reflection_loop: {exc}")
        await asyncio.sleep(1800)


@app.on_event("startup")
async def startup():
    # JWT_SECRET is already validated at module load time (C1).
    # Additional production environment checks:
    if os.environ.get('NODE_ENV') == 'production' and "localhost" in os.environ.get('MONGO_URL', ''):
        logger.warning("WARNING: App is running in production with a localhost MongoDB URL!")

    await initialize_indexes(db)

    # Ensure TTL index on auth_rate_limit so old keys auto-expire after 5 minutes
    try:
        await db.auth_rate_limit.create_index("last_attempt", expireAfterSeconds=300)
    except Exception as exc:
        logger.warning(f"Failed creating auth_rate_limit TTL index: {exc}")

    # TTL index on ai_usage so daily/minute counters auto-expire after 48 hours
    try:
        await db.ai_usage.create_index("date", expireAfterSeconds=172800)
    except Exception:
        pass

    # TTL index on copilot_pending_trades: auto-expire staged trade proposals
    # after 1 hour. After market conditions change, stale proposals should not
    # be executable. The application-layer staleness guard in copilot_trades.py
    # is the primary check; this index is the database-layer backstop.
    try:
        await db.copilot_pending_trades.create_index("created_at", expireAfterSeconds=3600)
        logger.info("copilot_pending_trades TTL index: 1 hour")
    except Exception as exc:
        logger.warning(f"Failed creating copilot_pending_trades TTL index: {exc}")

    try:
        from vnext.fundos_pg_client import get_pg_pool, is_pg_configured

        if is_pg_configured():
            pool = await get_pg_pool()
            logger.info("Shared vNext Postgres pool initialized")
            if os.getenv("MARKETFLUX_AUTO_APPLY_SCHEMA") == "true" and os.getenv("NODE_ENV") != "production":
                async with pool.acquire() as conn:
                    exists = await conn.fetchval(
                        "SELECT EXISTS(SELECT 1 FROM information_schema.tables WHERE table_name='theses')"
                    )
                    if not exists:
                        schema_path = Path(__file__).parent / "sql" / "vnext_pgvector_schema.sql"
                        if schema_path.exists():
                            await conn.execute(schema_path.read_text())
                            logger.info("Dev auto-applied vnext_pgvector_schema.sql")
        else:
            logger.info("Shared vNext Postgres pool skipped: SUPABASE_DB_URL/MARKETFLUX_VNEXT_DATABASE_URL/FUNDOS_DATABASE_URL not configured")
    except Exception as exc:
        logger.warning(f"Postgres pool initialization failed: {exc}")

    try:
        # Copilot trust path (pending trades / messages / trade log) lives in
        # Postgres now; idempotent schema apply at every boot.
        import copilot_store
        await copilot_store.ensure_schema()
    except Exception as exc:
        logger.warning(f"copilot_store schema apply failed: {exc}")

    asyncio.create_task(periodic_news_fetch())
    asyncio.create_task(pilot_expire_sweep())
    asyncio.create_task(pilot_nightly_reflection_loop())
    try:
        import copilot_standing
        asyncio.create_task(copilot_standing.scheduler_loop(db))
    except Exception as exc:
        logger.warning(f"copilot standing-agent scheduler not started: {exc}")
    logger.info("MarketFlux backend started")

@app.on_event("shutdown")
async def shutdown():
    try:
        from vnext.fundos_pg_client import close_pg_pool

        await close_pg_pool()
    except Exception as exc:
        logger.warning(f"Failed to close shared vNext Postgres pool cleanly: {exc}")
    client.close()

@app.get("/api/health/db")
async def health_db():
    """DB connectivity probe. Pings run concurrently with short timeouts so a
    dead backend never stalls the endpoint (previously ~5.5s sequential)."""
    result = {"postgres": {"connected": False}, "mongo": {"connected": False}, "redis": {"connected": False}}

    async def _ping_mongo():
        try:
            ok = await asyncio.wait_for(db.command("ping"), timeout=2.0)
            result["mongo"]["connected"] = ok is not None
        except Exception:
            pass

    async def _ping_postgres():
        try:
            from vnext.fundos_pg_client import get_pg_pool, is_pg_configured
            if not is_pg_configured():
                return
            pool = await asyncio.wait_for(get_pg_pool(), timeout=2.0)
            async with pool.acquire() as conn:
                result["postgres"]["connected"] = True
                tables = await asyncio.wait_for(conn.fetch(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_name IN ('theses','strategy_proposals','paper_trades')"
                ), timeout=2.0)
                result["postgres"]["tables_ok"] = len(tables) == 3
                vec = await asyncio.wait_for(conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname='vector')"), timeout=2.0)
                result["postgres"]["vector_ext"] = bool(vec)
        except Exception:
            pass

    async def _ping_redis():
        try:
            from cache import _get_redis
            client = await asyncio.to_thread(_get_redis)
            if client is not None:
                await asyncio.to_thread(client.ping)
                result["redis"]["connected"] = True
        except Exception:
            pass

    await asyncio.gather(_ping_mongo(), _ping_postgres(), _ping_redis())
    return result


class TradingHaltRequest(BaseModel):
    halted: bool = Field(description="True to halt all trading, False to release the halt.")


@api_router.post("/admin/trading-halt")
async def admin_trading_halt(payload: TradingHaltRequest, x_admin_token: Optional[str] = Header(default=None)):
    """Global trading kill switch (runtime toggle).

    Gated by the X-Admin-Token shared secret, following the LEDGER_GRADE_TOKEN
    pattern. Fail-closed: the endpoint is disabled (503) unless ADMIN_TOKEN is
    set, and the header must match when it is. There is no unauthenticated
    dev-mode carve-out — set a dummy ADMIN_TOKEN in your local .env instead.
    TRADING_HALTED=1 env var also halts trading independently of this toggle.
    """
    from trading_halt import halt_status, set_trading_halted
    expected = os.environ.get("ADMIN_TOKEN", "")
    if not expected:
        raise HTTPException(503, "ADMIN_TOKEN is not configured.")
    if x_admin_token != expected:
        raise HTTPException(401, "bad admin token")
    halted = set_trading_halted(payload.halted)
    return {"ok": True, **halt_status(), "requested": payload.halted, "effective_halted": halted}


@api_router.get("/admin/trading-halt")
async def admin_trading_halt_status(x_admin_token: Optional[str] = Header(default=None)):
    """Read the current kill-switch state (same auth as the toggle)."""
    from trading_halt import halt_status
    expected = os.environ.get("ADMIN_TOKEN", "")
    if not expected:
        raise HTTPException(503, "ADMIN_TOKEN is not configured.")
    if x_admin_token != expected:
        raise HTTPException(401, "bad admin token")
    return halt_status()

app.include_router(api_router)

from vnext.router import build_vnext_router
from vnext.adapter import build_adapter_router
from vnext.fundos_router import build_fundos_router
from vnext.alpaca_router import build_alpaca_router
from vnext.pilot_router import build_pilot_router
from backtest.router import build_backtest_router
from copilot_router import build_copilot_router
from ledger_router import build_ledger_router
from filings_router import build_filings_router
from mcp_server import build_mcp_router

app.include_router(build_vnext_router(db, get_current_user))
app.include_router(build_adapter_router(db, get_current_user))
app.include_router(build_fundos_router(db, get_current_user))
app.include_router(build_alpaca_router(db, get_current_user))
app.include_router(build_pilot_router(db, get_current_user))
app.include_router(build_backtest_router(get_current_user))
app.include_router(build_copilot_router(db, get_current_user))
app.include_router(build_ledger_router(db, get_current_user))
app.include_router(build_filings_router())
app.include_router(build_mcp_router(db, get_current_user))
