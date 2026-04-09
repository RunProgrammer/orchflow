from slowapi import Limiter
from slowapi.util import get_remote_address
from fastapi import Request

TIER_RATE_LIMITS = {
    "free": "10/minute",
    "pro":  "60/minute",
    "team": "120/minute",
}


def get_api_key_or_ip(request: Request) -> str:
    """
    Rate limit key function.
    Uses API key if present, falls back to IP.
    This means unauthenticated requests get IP-based limiting.
    """
    api_key = request.headers.get("X-API-Key")
    if api_key:
        return api_key
    return get_remote_address(request)


# Global limiter instance — imported in main.py
limiter = Limiter(key_func=get_api_key_or_ip, default_limits=["10/minute"])