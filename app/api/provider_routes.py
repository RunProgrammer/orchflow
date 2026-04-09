import uuid
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field, field_validator

from app.api.auth import get_current_user, AuthenticatedUser
from app.core.encryption import encrypt_key, mask_key
from app.db.postgres import (
    create_provider, get_provider,
    list_providers, deactivate_provider,
)

router = APIRouter()

SUPPORTED_PROVIDERS = ("gemini", "openai", "anthropic", "ollama")


# ── Request / Response ────────────────────────────────────────────────────────

class RegisterProviderRequest(BaseModel):
    provider: Literal["gemini", "openai", "anthropic", "ollama"] = Field(
        ..., description="LLM provider name"
    )
    api_key: str = Field(
        ..., min_length=8,
        description="Your API key for this provider. Stored encrypted — shown once."
    )
    label: str = Field(
        ..., min_length=1, max_length=64,
        description="A name to identify this provider. e.g. 'My OpenAI key'"
    )
    model: Optional[str] = Field(
        None,
        description=(
            "Default model for this provider. "
            "Defaults: gemini=gemini-3.1-flash-lite-preview, openai=gpt-4o-mini, "
            "anthropic=claude-3-5-haiku-20241022, ollama=llama3"
        )
    )
    base_url: Optional[str] = Field(
        None,
        description="Required for ollama. e.g. http://localhost:11434"
    )

    @field_validator("api_key")
    @classmethod
    def key_not_whitespace(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("api_key cannot be empty")
        return v.strip()

    @field_validator("label")
    @classmethod
    def label_not_whitespace(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("label cannot be empty")
        return v

    @field_validator("base_url")
    @classmethod
    def validate_ollama_url(cls, v, info):
        if v and info.data.get("provider") == "ollama":
            if not (v.startswith("http://") or v.startswith("https://")):
                raise ValueError("base_url must start with http:// or https://")
        return v


class ProviderResponse(BaseModel):
    provider_id: str
    provider:    str
    label:       str
    key_preview: str
    model:       Optional[str]
    base_url:    Optional[str]
    is_active:   bool
    created_at:  str
    message:     Optional[str] = None


# ── POST /providers ───────────────────────────────────────────────────────────

@router.post("/providers", response_model=ProviderResponse, status_code=201)
async def register_provider(
    body: RegisterProviderRequest,
    user: AuthenticatedUser = Depends(get_current_user),
):
    """
    Register an LLM provider API key.

    The key is encrypted with AES-GCM and stored. You get back a provider_id
    to use in POST /runs. The raw key is never stored and never returned again.

    Use provider_id in your runs:
        POST /runs { "provider_id": "prv_abc123", "task": "..." }
    """
    # Validate that the key roughly matches the provider format
    _validate_key_format(body.provider, body.api_key)

    # Encrypt before any storage
    try:
        encrypted = encrypt_key(body.api_key)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail=(
                "Provider encryption is not configured on the server. "
                "Set ENCRYPTION_KEY in the environment and try again."
            ),
        ) from exc
    preview   = mask_key(body.api_key)

    provider_id = f"prv_{uuid.uuid4().hex[:12]}"

    record = await create_provider(
        provider_id=provider_id,
        user_id=user.user_id,
        provider=body.provider,
        api_key_enc=encrypted,
        key_preview=preview,
        label=body.label,
        model=body.model,
        base_url=body.base_url,
    )

    return ProviderResponse(
        **record,
        message=(
            f"Provider registered. Use provider_id '{provider_id}' in POST /runs. "
            "The raw API key will not be shown again."
        )
    )


# ── GET /providers ────────────────────────────────────────────────────────────

@router.get("/providers")
async def list_providers_endpoint(
    user: AuthenticatedUser = Depends(get_current_user),
):
    """List all active LLM providers for your account. Keys are never returned."""
    providers = await list_providers(user.user_id)
    return {
        "count":     len(providers),
        "providers": providers,
        "tip": "Use provider_id in POST /runs instead of passing api_key directly.",
    }


# ── DELETE /providers/{provider_id} ──────────────────────────────────────────

@router.delete("/providers/{provider_id}")
async def delete_provider(
    provider_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
):
    """
    Deactivate a provider. Ownership validated.
    Future runs using this provider_id will fail with a clear error.
    """
    # Ownership check — get_provider returns None if user_id doesn't match
    record = await get_provider(provider_id, user.user_id)
    if not record:
        raise HTTPException(
            status_code=404,
            detail=f"Provider {provider_id} not found or not owned by your account."
        )

    success = await deactivate_provider(provider_id, user.user_id)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to deactivate provider.")

    return {
        "message":     f"Provider {provider_id} deactivated.",
        "provider_id": provider_id,
    }


# ── Helpers ───────────────────────────────────────────────────────────────────

def _validate_key_format(provider: str, key: str):
    """
    Basic format validation — catches obvious wrong-provider mistakes.
    Not a security check, just UX.
    """
    hints = {
        "openai":    ("sk-", "Key should start with 'sk-'"),
        "anthropic": ("sk-ant-", "Key should start with 'sk-ant-'"),
    }
    if provider in hints:
        prefix, msg = hints[provider]
        if not key.startswith(prefix):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid {provider} API key format. {msg}"
            )
