import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class OrchflowSettings:
    mode: str
    managed_trial_runs_enabled: bool
    managed_trial_runs_count: int
    allow_managed_runs_without_provider: bool
    allow_private_webhook_hosts: bool
    cors_allow_origins: list[str]

    @property
    def is_hosted_mode(self) -> bool:
        return self.mode == "hosted"

    @property
    def is_self_hosted_mode(self) -> bool:
        return self.mode == "self_hosted"


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def get_settings() -> OrchflowSettings:
    mode = os.getenv("ORCHFLOW_MODE", "hosted").strip().lower() or "hosted"
    if mode not in {"hosted", "self_hosted"}:
        mode = "hosted"

    managed_trial_runs_enabled = _as_bool(
        os.getenv("MANAGED_TRIAL_RUNS_ENABLED"),
        default=(mode == "hosted"),
    )
    managed_trial_runs_count = int(os.getenv("MANAGED_TRIAL_RUNS_COUNT", "3"))
    allow_managed_runs_without_provider = _as_bool(
        os.getenv("ALLOW_MANAGED_RUNS_WITHOUT_PROVIDER"),
        default=(mode == "hosted"),
    )
    allow_private_webhook_hosts = _as_bool(
        os.getenv("ALLOW_PRIVATE_WEBHOOK_HOSTS"),
        default=(mode == "self_hosted"),
    )
    cors_allow_origins_raw = os.getenv("CORS_ALLOW_ORIGINS", "")
    cors_allow_origins = [
        origin.strip()
        for origin in cors_allow_origins_raw.split(",")
        if origin.strip()
    ]
    if not cors_allow_origins:
        cors_allow_origins = ["*"] if mode == "self_hosted" else []

    return OrchflowSettings(
        mode=mode,
        managed_trial_runs_enabled=managed_trial_runs_enabled,
        managed_trial_runs_count=max(0, managed_trial_runs_count),
        allow_managed_runs_without_provider=allow_managed_runs_without_provider,
        allow_private_webhook_hosts=allow_private_webhook_hosts,
        cors_allow_origins=cors_allow_origins,
    )
