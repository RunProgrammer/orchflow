from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from app.api.routes import router as runs_router
from app.api.auth import router as auth_router
from app.api.provider_routes import router as provider_router
from app.db.session import init_db, close_db
from app.db.redis import close_redis
from app.core.settings import get_settings
from app.middleware.rate_limit import limiter
from app.middleware.log_redaction import LogRedactionMiddleware, setup_log_redaction

from dotenv import load_dotenv

load_dotenv()




@asynccontextmanager
async def lifespan(app: FastAPI):
    print("[orchflow] starting up...")
    setup_log_redaction()
    await init_db()
    yield
    print("[orchflow] shutting down...")
    await close_redis()
    await close_db()


app = FastAPI(
    title="Orchflow",
    description=(
        "LLM task orchestration engine — real DAG execution, "
        "human-in-the-loop, multi-agent routing."
    ),
    version="0.1.0",
    lifespan=lifespan,
)
settings = get_settings()

# ── Rate limiting ─────────────────────────────────────────────────────────────
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(LogRedactionMiddleware)

# ── CORS ──────────────────────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allow_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(auth_router, prefix="/api/v1")
app.include_router(runs_router, prefix="/api/v1")
app.include_router(provider_router, prefix="/api/v1")


@app.get("/")
async def root():  
    return {"message": "Welcome to Orchflow! Visit /docs for API documentation."}


@app.get("/health")
async def health():
    return {"status": "ok", "version": "0.1.0"}
