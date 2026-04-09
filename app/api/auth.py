import hashlib
import secrets
import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException, Header, Depends
from pydantic import BaseModel, EmailStr, field_validator

from app.core.settings import get_settings
from app.db.postgres import (
    create_user, create_api_key,
    get_key_by_hash, get_user_by_email,
    increment_runs_used, reset_billing_period,
)

router = APIRouter()

TIER_LIMITS = {
    "free": 100,
    "pro":  1000,
    "team": 999999,
}

BILLING_PERIOD_DAYS = 30


# ── Helpers ───────────────────────────────────────────────────────────────────

def generate_api_key() -> str:
    return f"orch_{secrets.token_urlsafe(32)}"


def hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


# ── Request / Response ────────────────────────────────────────────────────────

class RegisterRequest(BaseModel):
    name:  str
    email: EmailStr

    @field_validator("name")
    @classmethod
    def name_not_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name cannot be empty")
        return v


class RegisterResponse(BaseModel):
    user_id:     str
    api_key:     str
    key_preview: str
    tier:        str
    runs_limit:  int
    message:     str


# ── Register ──────────────────────────────────────────────────────────────────

@router.post("/auth/register", response_model=RegisterResponse)
async def register(body: RegisterRequest):
    """
    Create account and get API key.
    Key is shown ONCE — only the SHA-256 hash stored in DB.
    Free tier: 100 runs/month, with deployment-specific managed trial behavior.
    """
    existing = await get_user_by_email(body.email)
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"Email {body.email} is already registered."
        )

    user_id  = f"usr_{uuid.uuid4().hex[:12]}"
    raw_key  = generate_api_key()
    key_hash = hash_key(raw_key)
    key_id   = f"key_{uuid.uuid4().hex[:12]}"
    preview  = raw_key[:16] + "..."

    await create_user(user_id, body.name, body.email)
    await create_api_key(
        key_id=key_id,
        user_id=user_id,
        key_hash=key_hash,
        key_preview=preview,
        runs_limit=TIER_LIMITS["free"],
    )

    return RegisterResponse(
        user_id=user_id,
        api_key=raw_key,
        key_preview=preview,
        tier="free",
        runs_limit=TIER_LIMITS["free"],
        message=(
            "Save your API key — it won't be shown again. "
            "Pass it as X-API-Key header. "
            f"Free tier: 100 runs/month, including {get_settings().managed_trial_runs_count} managed trial runs. "
            "After that, pass provider_id in POST /runs or upgrade."
        ),
    )


# ── Auth dependency ───────────────────────────────────────────────────────────

class AuthenticatedUser:
    def __init__(self, key_record: dict):
        self.user_id              = key_record["user_id"]
        self.key_id               = key_record["key_id"]
        self.email                = key_record["email"]
        self.name                 = key_record["name"]
        self.tier                 = key_record["tier"]
        self.runs_used            = key_record["runs_used"]
        self.runs_limit           = key_record["runs_limit"]
        self.billing_period_start = key_record["billing_period_start"]

    @property
    def billing_period_expired(self) -> bool:
        now   = datetime.now(timezone.utc)
        start = self.billing_period_start
        if start and start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        return start is not None and (now - start) >= timedelta(days=BILLING_PERIOD_DAYS)

    @property
    def over_limit(self) -> bool:
        return self.runs_used >= self.runs_limit

    @property
    def is_free_tier(self) -> bool:
        return self.tier == "free"

    @property
    def managed_trial_runs_used(self) -> int:
        return min(self.runs_used, get_settings().managed_trial_runs_count)

    @property
    def managed_trial_runs_left(self) -> int:
        return max(0, get_settings().managed_trial_runs_count - self.managed_trial_runs_used)


async def get_current_user(
    x_api_key: Optional[str] = Header(None, alias="X-API-Key")
) -> AuthenticatedUser:
    if not x_api_key:
        raise HTTPException(
            status_code=401,
            detail="Missing X-API-Key header. Register at POST /api/v1/auth/register"
        )
    key_record = await get_key_by_hash(hash_key(x_api_key))
    if not key_record:
        raise HTTPException(status_code=401, detail="Invalid or inactive API key.")
    return AuthenticatedUser(key_record)


async def require_quota(
    user: AuthenticatedUser = Depends(get_current_user)
) -> AuthenticatedUser:
    """
    Check monthly quota. Reset if billing period expired.
    Run access policy is enforced separately in the route layer.
    """
    if user.billing_period_expired:
        await reset_billing_period(user.key_id)
        user.runs_used = 0

    if user.over_limit:
        raise HTTPException(
            status_code=429,
            detail=(
                f"Monthly run limit reached ({user.runs_used}/{user.runs_limit}). "
                "Upgrade to Pro at orchflow.dev/pricing"
            )
        )
    return user


# ── Prebuilt agent templates ──────────────────────────────────────────────────

AGENT_TEMPLATES = [
    {
        "name": "research",
        "description": "Expert researcher — finds facts, summarizes sources, identifies key insights",
        "system_prompt": (
            "You are an expert research analyst. Your job is to research topics thoroughly. "
            "Find relevant facts, statistics, and insights. "
            "Structure your output clearly with key findings. "
            "Be thorough but concise. Cite your reasoning."
        ),
        "recommended_model": "gemini-3.1-flash-lite-preview",
        "use_cases": ["market research", "competitive analysis", "fact gathering"]
    },
    {
        "name": "coding",
        "description": "Senior software engineer — writes clean, production-ready code",
        "system_prompt": (
            "You are a senior software engineer with 10 years of experience. "
            "Write clean, well-commented, production-ready code. "
            "Follow best practices for the language/framework. "
            "Include error handling. Explain your implementation choices briefly."
        ),
        "recommended_model": "gpt-4o-mini",
        "use_cases": ["code generation", "debugging", "code review", "refactoring"]
    },
    {
        "name": "writer",
        "description": "Professional content writer — clear, engaging, audience-appropriate writing",
        "system_prompt": (
            "You are a professional content writer. "
            "Write clearly, engagingly, and appropriately for the target audience. "
            "Use good structure with headers and paragraphs where appropriate. "
            "Avoid jargon unless the audience requires it. Be concise but complete."
        ),
        "recommended_model": "claude-3-5-haiku-20241022",
        "use_cases": ["blog posts", "documentation", "emails", "marketing copy"]
    },
    {
        "name": "analyst",
        "description": "Data analyst — interprets data, identifies patterns, gives actionable insights",
        "system_prompt": (
            "You are a senior data analyst. "
            "Analyze the provided data or information objectively. "
            "Identify patterns, trends, and anomalies. "
            "Provide clear, actionable insights backed by evidence. "
            "Structure your analysis with summary, findings, and recommendations."
        ),
        "recommended_model": "gemini-2.0-flash-lite",
        "use_cases": ["data analysis", "business intelligence", "performance review"]
    },
    {
        "name": "editor",
        "description": "Senior editor — improves clarity, flow, accuracy, and impact",
        "system_prompt": (
            "You are a senior editor with 15 years of experience. "
            "Review content critically but constructively. "
            "Improve clarity, flow, and impact. Fix factual errors and inconsistencies. "
            "Preserve the author's voice while elevating the writing. "
            "Provide specific, actionable feedback."
        ),
        "recommended_model": "claude-3-5-haiku-20241022",
        "use_cases": ["content review", "proofreading", "quality assurance"]
    },
]


@router.get("/agents/templates")
async def get_agent_templates():
    """
    Prebuilt agent templates you can copy into your POST /runs agents array.
    Copy the system_prompt, customize it for your use case, and pass in your run.
    """
    return {
        "templates": AGENT_TEMPLATES,
        "usage": (
            "Copy any template's system_prompt into your POST /runs agents array. "
            "Customize the system_prompt for your specific use case."
        )
    }
