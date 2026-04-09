from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import APIKey, LLMProvider, Run, Task, User
from app.db.session import get_session_factory


def _session() -> AsyncSession:
    return get_session_factory()()


async def create_user(user_id: str, name: str, email: str) -> dict:
    async with _session() as session:
        user = User(user_id=user_id, name=name, email=email)
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user.to_dict()


async def get_user_by_email(email: str) -> Optional[dict]:
    async with _session() as session:
        result = await session.execute(select(User).where(User.email == email))
        user = result.scalar_one_or_none()
        return user.to_dict() if user else None


async def create_api_key(
    key_id: str,
    user_id: str,
    key_hash: str,
    key_preview: str,
    runs_limit: int = 100,
) -> None:
    async with _session() as session:
        key = APIKey(
            key_id=key_id,
            user_id=user_id,
            key_hash=key_hash,
            key_preview=key_preview,
            runs_limit=runs_limit,
        )
        session.add(key)
        await session.commit()


async def get_key_by_hash(key_hash: str) -> Optional[dict]:
    async with _session() as session:
        result = await session.execute(
            select(APIKey)
            .where(APIKey.key_hash == key_hash, APIKey.is_active == True)
            .options(selectinload(APIKey.user))
        )
        key = result.scalar_one_or_none()
        if not key:
            return None

        return {
            "key_id": key.key_id,
            "user_id": key.user_id,
            "runs_used": key.runs_used,
            "runs_limit": key.runs_limit,
            "is_active": key.is_active,
            "billing_period_start": key.billing_period_start,
            "email": key.user.email,
            "name": key.user.name,
            "tier": key.user.tier,
        }


async def increment_runs_used(key_id: str) -> None:
    async with _session() as session:
        await session.execute(
            update(APIKey)
            .where(APIKey.key_id == key_id)
            .values(
                runs_used=APIKey.runs_used + 1,
                last_used_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()


async def reset_billing_period(key_id: str) -> None:
    async with _session() as session:
        await session.execute(
            update(APIKey)
            .where(APIKey.key_id == key_id)
            .values(
                runs_used=0,
                billing_period_start=datetime.now(timezone.utc),
            )
        )
        await session.commit()


async def create_run(
    run_id: str,
    task: str,
    user_id: Optional[str] = None,
    webhook_url: Optional[str] = None,
) -> None:
    async with _session() as session:
        run = Run(
            run_id=run_id,
            user_id=user_id,
            task=task,
            status="running",
            webhook_url=webhook_url,
        )
        session.add(run)
        await session.commit()


async def get_run(run_id: str) -> Optional[dict]:
    async with _session() as session:
        result = await session.execute(select(Run).where(Run.run_id == run_id))
        run = result.scalar_one_or_none()
        return run.to_dict() if run else None


async def set_run_status_pg(run_id: str, status: str) -> None:
    async with _session() as session:
        await session.execute(
            update(Run).where(Run.run_id == run_id).values(status=status)
        )
        await session.commit()


async def complete_run(run_id: str, final_output: str) -> None:
    async with _session() as session:
        await session.execute(
            update(Run)
            .where(Run.run_id == run_id)
            .values(
                status="completed",
                final_output=final_output,
                completed_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()


async def fail_run(run_id: str, error: str) -> None:
    async with _session() as session:
        await session.execute(
            update(Run)
            .where(Run.run_id == run_id)
            .values(status="failed", final_output=f"[ERROR] {error}")
        )
        await session.commit()


async def list_runs(
    user_id: str,
    status: Optional[str] = None,
    limit: int = 20,
    offset: int = 0,
) -> list:
    async with _session() as session:
        query = (
            select(Run.run_id, Run.task, Run.status, Run.created_at, Run.completed_at)
            .where(Run.user_id == user_id)
            .order_by(Run.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        if status:
            query = query.where(Run.status == status)

        result = await session.execute(query)
        rows = result.mappings().all()
        return [
            {
                "run_id": row["run_id"],
                "task": row["task"],
                "status": row["status"],
                "created_at": row["created_at"].isoformat() if row["created_at"] else None,
                "completed_at": row["completed_at"].isoformat() if row["completed_at"] else None,
            }
            for row in rows
        ]


async def count_runs(user_id: str, status: Optional[str] = None) -> int:
    async with _session() as session:
        query = select(func.count()).select_from(Run).where(Run.user_id == user_id)
        if status:
            query = query.where(Run.status == status)
        result = await session.execute(query)
        return result.scalar_one()


async def upsert_tasks(run_id: str, subtasks: dict) -> None:
    async with _session() as session:
        for sid, sub in subtasks.items():
            result = await session.execute(
                select(Task).where(Task.id == sid, Task.run_id == run_id)
            )
            existing = result.scalar_one_or_none()

            if existing:
                existing.name = sub["name"]
                existing.depends_on = sub.get("depends_on", [])
                existing.assign_to = sub["assign_to"]
                existing.state = sub["state"]
                existing.retries = sub["retries"]
                existing.agent_used = sub.get("agent_used")
                existing.output = sub.get("output")
                existing.error = sub.get("error")
                existing.updated_at = datetime.now(timezone.utc)
            else:
                session.add(
                    Task(
                        id=sid,
                        run_id=run_id,
                        name=sub["name"],
                        depends_on=sub.get("depends_on", []),
                        assign_to=sub["assign_to"],
                        state=sub["state"],
                        retries=sub["retries"],
                        agent_used=sub.get("agent_used"),
                        output=sub.get("output"),
                        error=sub.get("error"),
                    )
                )

        await session.commit()


async def get_tasks(run_id: str) -> list:
    async with _session() as session:
        result = await session.execute(
            select(Task).where(Task.run_id == run_id).order_by(Task.id)
        )
        tasks = result.scalars().all()
        return [task.to_dict() for task in tasks]


async def create_provider(
    provider_id: str,
    user_id: str,
    provider: str,
    api_key_enc: str,
    key_preview: str,
    label: str,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
) -> dict:
    async with _session() as session:
        record = LLMProvider(
            provider_id=provider_id,
            user_id=user_id,
            provider=provider,
            api_key_enc=api_key_enc,
            key_preview=key_preview,
            label=label,
            model=model,
            base_url=base_url,
        )
        session.add(record)
        await session.commit()
        await session.refresh(record)
        data = record.to_dict()
        data.pop("api_key_enc", None)
        data.pop("user_id", None)
        return data


async def get_provider(provider_id: str, user_id: str) -> Optional[dict]:
    async with _session() as session:
        result = await session.execute(
            select(LLMProvider).where(
                LLMProvider.provider_id == provider_id,
                LLMProvider.user_id == user_id,
                LLMProvider.is_active == True,
            )
        )
        record = result.scalar_one_or_none()
        return record.to_dict() if record else None


async def list_providers(user_id: str) -> list:
    async with _session() as session:
        result = await session.execute(
            select(LLMProvider)
            .where(LLMProvider.user_id == user_id, LLMProvider.is_active == True)
            .order_by(LLMProvider.created_at.desc())
        )
        rows = result.scalars().all()
        providers = []
        for row in rows:
            data = row.to_dict()
            data.pop("api_key_enc", None)
            data.pop("user_id", None)
            providers.append(data)
        return providers


async def deactivate_provider(provider_id: str, user_id: str) -> bool:
    async with _session() as session:
        result = await session.execute(
            update(LLMProvider)
            .where(
                LLMProvider.provider_id == provider_id,
                LLMProvider.user_id == user_id,
                LLMProvider.is_active == True,
            )
            .values(is_active=False)
        )
        await session.commit()
        return result.rowcount > 0


async def init_db():
    from app.db.session import init_db as _init

    await _init()
