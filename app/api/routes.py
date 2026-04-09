from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query

from app.api.auth import AGENT_TEMPLATES, AuthenticatedUser, get_current_user, require_quota
from app.core.executor import execute_run, new_run_id, resume_run
from app.core.policy import build_run_message_parts, enforce_run_access
from app.core.settings import get_settings
from app.db.postgres import count_runs, create_run, get_provider, get_run, get_tasks, increment_runs_used, list_runs, set_run_status_pg
from app.db.redis import get_run_meta, get_run_state, get_run_status, save_run_meta, set_run_status
from app.models.schemas import CompleteTaskRequest, CreateRunRequest, CreateRunResponse, RunResponse, TaskResponse

router = APIRouter()

TEMPLATE_BY_NAME = {
    template["name"].strip().lower(): template
    for template in AGENT_TEMPLATES
}

async def require_owned_run(run_id: str, user: AuthenticatedUser) -> dict:
    run = await get_run(run_id)
    if not run or run.get("user_id") != user.user_id:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return run


def build_human_topics(body: CreateRunRequest) -> tuple[list[str], list[str]]:
    explicit_gates = list(body.human_gates or [])
    ask_topics = list(body.ask_me_about or [])

    
    merged = explicit_gates + ask_topics

    deduped = []
    seen = set()
    for topic in merged:
        normalized = topic.strip().lower()
        if normalized and normalized not in seen:
            deduped.append(normalized)
            seen.add(normalized)

    return deduped, ask_topics


def build_agents_from_request(body: CreateRunRequest) -> list[dict]:
    if not body.agents:
        return []

    resolved_agents = []
    for agent in body.agents:
        agent_dict = agent.model_dump()
        template = TEMPLATE_BY_NAME.get(agent.name.strip().lower())

        if not agent_dict.get("system_prompt") and template:
            agent_dict["system_prompt"] = template["system_prompt"]
            agent_dict["description"] = agent_dict.get("description") or template.get("description")
            agent_dict["model"] = agent_dict.get("model") or template.get("recommended_model")

        if not agent_dict.get("system_prompt"):
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Agent '{agent.name}' needs a system_prompt, or its name must match one of the built-in templates."
                ),
            )

        resolved_agents.append(agent_dict)

    return resolved_agents


@router.post("/runs", response_model=CreateRunResponse, status_code=202)
async def create_run_endpoint(
    body: CreateRunRequest,
    background_tasks: BackgroundTasks,
    user: AuthenticatedUser = Depends(require_quota),
):
    """
    Start a new orchestration run.

    Hosted mode can allow managed trial runs without provider_id.
    Self-hosted mode can require BYOK from the first run.
    """
    settings = get_settings()
    access = enforce_run_access(user, body.provider_id, settings)

    if body.provider_id:
        provider = await get_provider(body.provider_id, user.user_id)
        if not provider:
            raise HTTPException(
                status_code=404,
                detail=f"Provider {body.provider_id} not found or not owned by your account.",
            )
    else:
        provider = None

    run_id = new_run_id()
    webhook = str(body.webhook_url) if body.webhook_url else None
    agents_dicts = build_agents_from_request(body)
    human_topics, ask_topics = build_human_topics(body)

    await create_run(run_id, body.task, user.user_id, webhook)
    await save_run_meta(
        run_id,
        body.task,
        webhook_url=webhook,
        provider_id=body.provider_id,
        llm_provider=provider["provider"] if provider else None,
    )
    await increment_runs_used(user.key_id)

    background_tasks.add_task(
        execute_run,
        run_id,
        body.task,
        webhook,
        human_topics,
        ask_topics,
        body.require_approval,
        agents_dicts,
        body.provider_id,
        user.user_id,
    )

    parts = build_run_message_parts(
        run_id,
        decision=access,
        provider_id=body.provider_id,
        ask_topics=ask_topics,
        human_gates=body.human_gates,
        require_approval=body.require_approval,
        agents=agents_dicts,
    )

    return CreateRunResponse(run_id=run_id, status="pending", message=" ".join(parts))


@router.get("/runs")
async def list_runs_endpoint(
    status: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: AuthenticatedUser = Depends(get_current_user),
):
    runs = await list_runs(user.user_id, status=status, limit=limit, offset=offset)
    total = await count_runs(user.user_id, status=status)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "runs": runs,
        "usage": {
            "runs_used": user.runs_used,
            "runs_limit": user.runs_limit,
            "tier": user.tier,
        },
    }


@router.get("/runs/{run_id}", response_model=RunResponse)
async def get_run_endpoint(
    run_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
):
    pg_run = await require_owned_run(run_id, user)
    status = await get_run_status(run_id)
    meta = await get_run_meta(run_id)
    state = await get_run_state(run_id)

    if not meta:
        meta = pg_run
        status = pg_run["status"]

    subtasks = {}
    if state and state.get("subtasks"):
        for sid, sub in state["subtasks"].items():
            subtasks[sid] = TaskResponse(
                id=sid,
                name=sub["name"],
                depends_on=sub["depends_on"],
                assign_to=sub["assign_to"],
                state=sub["state"],
                retries=sub["retries"],
                output=sub.get("output"),
                error=sub.get("error"),
                agent_used=sub.get("agent_used"),
            )
    else:
        pg_tasks = await get_tasks(run_id)
        for task in pg_tasks:
            subtasks[task["id"]] = TaskResponse(
                id=task["id"],
                name=task["name"],
                depends_on=task["depends_on"] if isinstance(task["depends_on"], list) else [],
                assign_to=task["assign_to"],
                state=task["state"],
                retries=task["retries"],
                output=task.get("output"),
                error=task.get("error"),
                agent_used=task.get("agent_used"),
            )

    created_at = meta.get("created_at") or datetime.now(timezone.utc).isoformat()
    if isinstance(created_at, str):
        created_at = datetime.fromisoformat(created_at)

    completed_at = meta.get("completed_at")
    if isinstance(completed_at, str):
        completed_at = datetime.fromisoformat(completed_at)

    llm_provider = None
    if state and state.get("llm_config"):
        llm_provider = state["llm_config"].get("provider")
    elif meta:
        llm_provider = meta.get("llm_provider")

    return RunResponse(
        run_id=run_id,
        task=meta.get("task", ""),
        status=status or "pending",
        created_at=created_at,
        completed_at=completed_at,
        subtasks=subtasks,
        final_output=state.get("final_output") if state else None,
        human_gates=state.get("human_gates") if state else None,
        ask_me_about=state.get("ask_me_about") if state else None,
        require_approval=state.get("require_approval") if state else None,
        provider_id=(state.get("provider_id") if state else None) or meta.get("provider_id"),
        llm_provider=llm_provider,
    )


@router.get("/runs/{run_id}/tasks")
async def get_tasks_endpoint(
    run_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
):
    await require_owned_run(run_id, user)
    pg_tasks = await get_tasks(run_id)
    if pg_tasks:
        return {
            "run_id": run_id,
            "count": len(pg_tasks),
            "tasks": [
                TaskResponse(
                    id=task["id"],
                    name=task["name"],
                    depends_on=task["depends_on"] if isinstance(task["depends_on"], list) else [],
                    assign_to=task["assign_to"],
                    state=task["state"],
                    retries=task["retries"],
                    output=task.get("output"),
                    error=task.get("error"),
                    agent_used=task.get("agent_used"),
                )
                for task in pg_tasks
            ],
        }

    state = await get_run_state(run_id)
    if state and state.get("subtasks"):
        return {
            "run_id": run_id,
            "count": len(state["subtasks"]),
            "tasks": [
                TaskResponse(
                    id=sid,
                    name=sub["name"],
                    depends_on=sub["depends_on"],
                    assign_to=sub["assign_to"],
                    state=sub["state"],
                    retries=sub["retries"],
                    output=sub.get("output"),
                    error=sub.get("error"),
                    agent_used=sub.get("agent_used"),
                )
                for sid, sub in state["subtasks"].items()
            ],
        }

    raise HTTPException(status_code=404, detail=f"Run {run_id} not found")


@router.post("/runs/{run_id}/tasks/{task_id}/complete")
async def complete_task_endpoint(
    run_id: str,
    task_id: str,
    body: CompleteTaskRequest,
    user: AuthenticatedUser = Depends(get_current_user),
):
    await require_owned_run(run_id, user)
    state = await get_run_state(run_id)
    if not state:
        raise HTTPException(
            status_code=404,
            detail=f"Run {run_id} not found in active state. May have expired or completed.",
        )

    if task_id not in state["subtasks"]:
        raise HTTPException(status_code=404, detail=f"Task {task_id} not found in run {run_id}")

    task_state = state["subtasks"][task_id]["state"]
    if task_state not in ("waiting_human", "pending"):
        raise HTTPException(
            status_code=400,
            detail=f"Task {task_id} is not waiting for input (current state: {task_state})",
        )

    try:
        await resume_run(run_id, task_id, body.output)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return {
        "message": f"Task {task_id} completed. Run {run_id} is resuming.",
        "run_id": run_id,
        "task_id": task_id,
    }


@router.delete("/runs/{run_id}")
async def cancel_run_endpoint(
    run_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
):
    pg_run = await require_owned_run(run_id, user)
    status = await get_run_status(run_id)
    if not status:
        status = pg_run["status"]

    if status in ("completed", "failed", "cancelled"):
        raise HTTPException(
            status_code=400,
            detail=f"Run {run_id} is already {status} - cannot cancel.",
        )

    await set_run_status(run_id, "cancelled")
    await set_run_status_pg(run_id, "cancelled")

    return {"message": f"Run {run_id} cancelled.", "run_id": run_id, "status": "cancelled"}
