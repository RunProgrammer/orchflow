import os
from typing import Optional

from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI

load_dotenv()

if not os.getenv("GOOGLE_API_KEY"):
    raise RuntimeError("GOOGLE_API_KEY is required. Set it in your environment or .env file.")


def _normalize_gemini_env() -> str:
    """
    Keep a single canonical Gemini env var to avoid SDK warning noise.
    Prefer GEMINI_API_KEY, but support legacy GOOGLE_API_KEY.
    """
    # gemini_key = os.getenv("GEMINI_API_KEY")
    google_key = os.getenv("GOOGLE_API_KEY")
    resolved = google_key
    if not resolved:
        raise RuntimeError("GOOGLE_API_KEY missing")

    # LangChain's Google wrapper expects GOOGLE_API_KEY internally. If both env
    # vars are present, remove GEMINI_API_KEY after resolving to avoid SDK noise.
    os.environ["GOOGLE_API_KEY"] = resolved
    os.environ.pop("GEMINI_API_KEY", None)
    return resolved


_MANAGED_GEMINI_API_KEY = _normalize_gemini_env()

DEFAULT_MODELS = {
    "gemini": "gemini-3.1-flash-lite-preview",
    "openai": "gpt-4o-mini",
    "anthropic": "claude-3-5-haiku-20241022",
    "ollama": "llama3",
}

_default_llm = ChatGoogleGenerativeAI(
    model=DEFAULT_MODELS["gemini"],
    google_api_key=_MANAGED_GEMINI_API_KEY,
)


def build_llm(
    provider: str,
    api_key: str,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
):
    resolved_model = model or DEFAULT_MODELS.get(provider, "")

    if provider == "gemini":
        return ChatGoogleGenerativeAI(
            model=resolved_model,
            google_api_key=api_key,
        )

    if provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=resolved_model, api_key=api_key)

    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(model=resolved_model, api_key=api_key)

    if provider == "ollama":
        from langchain_community.chat_models import ChatOllama

        url = base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        return ChatOllama(model=resolved_model, base_url=url)

    raise ValueError(
        f"Unknown provider '{provider}'. Supported: gemini, openai, anthropic, ollama"
    )


def resolve_llm(
    provider_config: Optional[dict] = None,
    model_override: Optional[str] = None,
):
    if not provider_config:
        if model_override:
            return ChatGoogleGenerativeAI(
                model=model_override,
                google_api_key=_MANAGED_GEMINI_API_KEY,
            )
        return _default_llm

    return build_llm(
        provider=provider_config["provider"],
        api_key=provider_config["api_key"],
        model=model_override or provider_config.get("model"),
        base_url=provider_config.get("base_url"),
    )


async def resolve_provider_for_run(
    provider_id: Optional[str],
    user_id: str,
) -> Optional[dict]:
    if not provider_id:
        return None

    from app.core.encryption import decrypt_key
    from app.db.postgres import get_provider

    record = await get_provider(provider_id, user_id)
    if not record:
        raise ValueError(f"Provider {provider_id} not found or not owned by user.")

    plaintext_key = decrypt_key(record["api_key_enc"])
    return {
        "provider": record["provider"],
        "api_key": plaintext_key,
        "model": record.get("model"),
        "base_url": record.get("base_url"),
    }
