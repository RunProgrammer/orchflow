import asyncio
import copy
import os
import queue
import threading
import uuid
from typing import List, Optional

import httpx

from app.core.orchestrator import build_app, build_resume_app
from app.core.providers import resolve_provider_for_run
from app.db.postgres import complete_run, fail_run, get_run, set_run_status_pg, upsert_tasks
from app.db.redis import (
    get_run_meta,
    get_run_state,
    save_run_state,
    set_completed_at,
    set_run_status,
)


def new_run_id() -> str:
    return f"run_{uuid.uuid4().hex[:12]}"


async def fire_webhook(url: str, payload: dict) -> None:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(url, json=payload)
    except Exception as exc:
        print(f"[webhook] failed: {exc}")


def sanitize_state_for_storage(state: dict) -> dict:
    """
    Remove plaintext provider credentials before persisting hot state.
    The executor can re-resolve provider config on resume using provider_id.
    """
    safe_state = copy.deepcopy(state)
    llm_config = safe_state.get("llm_config")
    if llm_config:
        safe_state["llm_config"] = {
            "provider": llm_config.get("provider"),
            "model": llm_config.get("model"),
            "base_url": llm_config.get("base_url"),
        }
    return safe_state


class ProgressiveSaver:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self._queue: queue.Queue = queue.Queue()

    def on_task_done(self, state: dict) -> None:
        subtasks = state.get("subtasks", {})
        if subtasks:
            self._queue.put(copy.deepcopy(subtasks))

    def on_dag_ready(self, state: dict) -> None:
        subtasks = state.get("subtasks", {})
        if subtasks:
            self._queue.put(copy.deepcopy(subtasks))

    async def drain(self) -> None:
        while not self._queue.empty():
            try:
                subtasks = self._queue.get_nowait()
                await upsert_tasks(self.run_id, subtasks)
            except queue.Empty:
                break
            except Exception as exc:
                print(f"[saver] drain error: {exc}")

    async def drain_loop(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            await self.drain()
            await asyncio.sleep(1)
        await self.drain()


async def execute_run(
    run_id: str,
    task: str,
    webhook_url: Optional[str] = None,
    human_gates: Optional[List[str]] = None,
    ask_me_about: Optional[List[str]] = None,
    require_approval: bool = False,
    agents: Optional[List[dict]] = None,
    provider_id: Optional[str] = None,
    user_id: Optional[str] = None,
):
    saver = ProgressiveSaver(run_id)
    engine = build_app(on_task_done=saver.on_task_done, on_dag_ready=saver.on_dag_ready)
    llm_config = await resolve_provider_for_run(provider_id, user_id) if provider_id and user_id else None
    print(f"[RUN START] {run_id}: {task}")
    if ask_me_about:
        print(f"  [RUN INPUTS] waiting topics to collect: {', '.join(ask_me_about)}")
    if human_gates:
        print(f"  [RUN GATES] human routing hints: {', '.join(human_gates)}")
    if require_approval:
        print("  [RUN MODE] every task requires human approval")
    elif provider_id:
        print(f"  [RUN MODEL] provider_id={provider_id}")
    else:
        print("  [RUN MODEL] using managed Orchflow model access")

    initial_state = {
        "task": task,
        "subtasks": {},
        "done": False,
        "final_output": None,
        "human_gates": human_gates or [],
        "ask_me_about": ask_me_about or [],
        "require_approval": require_approval,
        "agents": agents or [],
        "llm_config": llm_config,
        "provider_id": provider_id,
        "user_id": user_id,
    }

    try:
        await set_run_status(run_id, "running")
        await set_run_status_pg(run_id, "running")

        run_timeout = int(os.getenv("RUN_TIMEOUT_SECONDS", 600))
        loop = asyncio.get_event_loop()
        stop_event = threading.Event()

        engine_task = loop.run_in_executor(None, lambda: engine.invoke(initial_state))
        drain_task = asyncio.create_task(saver.drain_loop(stop_event))

        try:
            result = await asyncio.wait_for(engine_task, timeout=run_timeout)
        except asyncio.TimeoutError:
            stop_event.set()
            drain_task.cancel()
            raise TimeoutError(
                f"Run exceeded {run_timeout}s timeout. "
                "Increase RUN_TIMEOUT_SECONDS if needed."
            )

        stop_event.set()
        await drain_task

        safe_result = sanitize_state_for_storage(result)
        await save_run_state(run_id, safe_result)
        await upsert_tasks(run_id, result["subtasks"])

        waiting = [
            sid for sid, sub in result["subtasks"].items() if sub["state"] == "waiting_human"
        ]
        if waiting:
            waiting_labels = ", ".join(
                f"{sid} ({result['subtasks'][sid]['name']})" for sid in waiting
            )
            print(f"[RUN PAUSED] {run_id}: waiting for human input on {waiting_labels}")
            await set_run_status(run_id, "waiting_human")
            await set_run_status_pg(run_id, "waiting_human")
            if webhook_url:
                await fire_webhook(
                    webhook_url,
                    {
                        "run_id": run_id,
                        "event": "waiting_human",
                        "waiting_tasks": waiting,
                        "message": (
                            f"Task(s) {waiting} require human input. "
                            f"POST /api/v1/runs/{run_id}/tasks/{{task_id}}/complete"
                        ),
                    },
                )
            return

        final_output = result.get("final_output") or ""
        print(f"[RUN DONE] {run_id}: completed with {len(result['subtasks'])} task(s)")
        await set_run_status(run_id, "completed")
        await set_completed_at(run_id)
        await complete_run(run_id, final_output)

        if webhook_url:
            await fire_webhook(
                webhook_url,
                {
                    "run_id": run_id,
                    "event": "completed",
                    "output": final_output[:500],
                },
            )
    except Exception as exc:
        print(f"[executor] run {run_id} failed: {exc}")
        await set_run_status(run_id, "failed")
        await fail_run(run_id, str(exc))
        if webhook_url:
            await fire_webhook(
                webhook_url,
                {"run_id": run_id, "event": "failed", "error": str(exc)},
            )


async def resume_run(run_id: str, task_id: str, human_output: str) -> None:
    state = await get_run_state(run_id)
    if not state:
        raise ValueError(
            f"Run {run_id} not found in active state. "
            "It may have expired from Redis (24h TTL) or never started."
        )

    if task_id not in state["subtasks"]:
        raise ValueError(f"Task {task_id} not found in run {run_id}")

    sub = state["subtasks"][task_id]
    if sub["state"] not in ("waiting_human", "pending"):
        raise ValueError(
            f"Task {task_id} is not waiting for input (state: {sub['state']})"
        )

    sub["output"] = human_output
    sub["state"] = "completed"
    sub["assign_to"] = "human"
    print(f"[RUN RESUME] {run_id}: received human input for {task_id} ({sub['name']})")

    await save_run_state(run_id, state)
    await set_run_status(run_id, "running")

    meta = await get_run_meta(run_id)
    webhook_url = meta.get("webhook_url") if meta else None

    run_row = await get_run(run_id)
    user_id = run_row.get("user_id") if run_row else None
    provider_id = state.get("provider_id") or (meta.get("provider_id") if meta else None)

    asyncio.create_task(continue_run(run_id, state, webhook_url, provider_id, user_id))


async def continue_run(
    run_id: str,
    state: dict,
    webhook_url: Optional[str],
    provider_id: Optional[str],
    user_id: Optional[str],
) -> None:
    saver = ProgressiveSaver(run_id)
    engine = build_resume_app(on_task_done=saver.on_task_done)

    try:
        print(f"[RUN CONTINUE] {run_id}: resuming execution")
        run_timeout = int(os.getenv("RUN_TIMEOUT_SECONDS", 600))
        loop = asyncio.get_event_loop()
        stop_event = threading.Event()

        resumed_state = copy.deepcopy(state)
        resumed_state["provider_id"] = provider_id
        resumed_state["user_id"] = user_id
        resumed_state["llm_config"] = (
            await resolve_provider_for_run(provider_id, user_id)
            if provider_id and user_id
            else None
        )

        engine_task = loop.run_in_executor(None, lambda: engine.invoke(resumed_state))
        drain_task = asyncio.create_task(saver.drain_loop(stop_event))

        try:
            result = await asyncio.wait_for(engine_task, timeout=run_timeout)
        except asyncio.TimeoutError:
            stop_event.set()
            drain_task.cancel()
            raise TimeoutError(f"Resume exceeded {run_timeout}s timeout.")

        stop_event.set()
        await drain_task

        safe_result = sanitize_state_for_storage(result)
        await save_run_state(run_id, safe_result)
        await upsert_tasks(run_id, result["subtasks"])

        waiting = [
            sid for sid, sub in result["subtasks"].items() if sub["state"] == "waiting_human"
        ]
        if waiting:
            waiting_labels = ", ".join(
                f"{sid} ({result['subtasks'][sid]['name']})" for sid in waiting
            )
            print(f"[RUN PAUSED] {run_id}: waiting for human input on {waiting_labels}")
            await set_run_status(run_id, "waiting_human")
            await set_run_status_pg(run_id, "waiting_human")
            if webhook_url:
                await fire_webhook(
                    webhook_url,
                    {
                        "run_id": run_id,
                        "event": "waiting_human",
                        "waiting_tasks": waiting,
                        "message": f"POST /api/v1/runs/{run_id}/tasks/{{task_id}}/complete",
                    },
                )
            return

        all_done = all(
            sub["state"] in ("completed", "failed") for sub in result["subtasks"].values()
        )
        if all_done and result.get("final_output"):
            print(f"[RUN DONE] {run_id}: completed after resume")
            await set_run_status(run_id, "completed")
            await set_completed_at(run_id)
            await complete_run(run_id, result["final_output"])
            if webhook_url:
                await fire_webhook(
                    webhook_url,
                    {
                        "run_id": run_id,
                        "event": "completed",
                        "output": result["final_output"][:500],
                    },
                )
    except Exception as exc:
        print(f"[executor] continue_run {run_id} failed: {exc}")
        await set_run_status(run_id, "failed")
        await fail_run(run_id, str(exc))
