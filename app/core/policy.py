from dataclasses import dataclass

from fastapi import HTTPException

from app.api.auth import AuthenticatedUser
from app.core.settings import OrchflowSettings


@dataclass(frozen=True)
class RunAccessDecision:
    can_start: bool
    using_managed_trial: bool
    managed_trials_left_after_run: int


def managed_trials_used(user: AuthenticatedUser, settings: OrchflowSettings) -> int:
    return min(user.runs_used, settings.managed_trial_runs_count)


def managed_trials_left(user: AuthenticatedUser, settings: OrchflowSettings) -> int:
    return max(0, settings.managed_trial_runs_count - managed_trials_used(user, settings))


def decide_run_access(
    user: AuthenticatedUser,
    provider_id: str | None,
    settings: OrchflowSettings,
) -> RunAccessDecision:
    if provider_id:
        return RunAccessDecision(True, False, managed_trials_left(user, settings))

    if not user.is_free_tier:
        return RunAccessDecision(True, False, managed_trials_left(user, settings))

    if not settings.allow_managed_runs_without_provider:
        return RunAccessDecision(False, False, 0)

    remaining = managed_trials_left(user, settings)
    if settings.managed_trial_runs_enabled and remaining > 0:
        return RunAccessDecision(True, True, max(0, remaining - 1))

    return RunAccessDecision(False, False, 0)


def enforce_run_access(
    user: AuthenticatedUser,
    provider_id: str | None,
    settings: OrchflowSettings,
) -> RunAccessDecision:
    decision = decide_run_access(user, provider_id, settings)
    if decision.can_start:
        return decision

    if settings.is_self_hosted_mode:
        raise HTTPException(
            status_code=402,
            detail=(
                "This Orchflow deployment is running in self-hosted BYOK mode. "
                "Register your LLM key at POST /api/v1/providers first, then pass provider_id in POST /runs."
            ),
        )

    raise HTTPException(
        status_code=402,
        detail=(
            f"Your {settings.managed_trial_runs_count} managed trial runs are used up. "
            "Register your LLM key at POST /api/v1/providers first, then pass provider_id in POST /runs."
        ),
    )


def build_run_message_parts(
    run_id: str,
    *,
    decision: RunAccessDecision,
    provider_id: str | None,
    ask_topics: list[str],
    human_gates: list[str] | None,
    require_approval: bool,
    agents: list[dict],
) -> list[str]:
    parts = [f"Run started. Poll GET /runs/{run_id} for status."]
    if agents:
        parts.append(f"Agents registered: {[agent['name'] for agent in agents]}.")
    if require_approval:
        parts.append("All tasks require your approval.")
    elif ask_topics:
        parts.append(f"Orchflow will ask you about: {ask_topics}.")
    elif human_gates:
        parts.append(f"Human gates: {human_gates}.")

    if provider_id:
        parts.append(f"Provider: {provider_id}.")
    elif decision.using_managed_trial:
        parts.append(
            f"Using a managed trial run. "
            f"{decision.managed_trials_left_after_run} managed trial runs left after this one."
        )

    return parts
