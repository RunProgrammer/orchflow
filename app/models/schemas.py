"""
app/models/schemas.py

Request and response models for Orchflow's API.
"""

from datetime import datetime
from ipaddress import ip_address
from typing import Dict, List, Literal, Optional
from urllib.parse import urlparse

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, field_validator
from app.core.settings import get_settings

INJECTION_PATTERNS = [
    "ignore previous",
    "ignore all previous",
    "disregard",
    "you are now",
    "new instructions",
    "forget your instructions",
    "jailbreak",
    "override",
    "act as if",
    "pretend you are",
    "ignore your",
    "bypass",
    "system prompt",
    "developer message",
    "dan",
]


class AgentDefinition(BaseModel):
    """
    A named agent with its own role prompt and optional model override.
    Subtasks are matched by agent name substring.
    """

    name: str = Field(..., description="Agent name matched against subtask names")
    system_prompt: Optional[str] = Field(
        None,
        max_length=2000,
        description="Role prompt defining this agent's behavior",
    )
    model: Optional[str] = Field(
        None,
        description="Optional model override for this agent",
    )
    description: Optional[str] = Field(
        None,
        description="Human-readable description of what this agent does",
    )

    @field_validator("name")
    @classmethod
    def normalize_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Agent name cannot be empty")
        return v

    @field_validator("system_prompt")
    @classmethod
    def no_injection(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        lower = v.lower()
        for pattern in INJECTION_PATTERNS:
            if pattern in lower:
                raise ValueError(
                    f"System prompt contains disallowed pattern: '{pattern}'. "
                    "Keep prompts focused on the agent's role and behavior."
                )
        return v


class CreateRunRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "task": "Plan and launch a faceless YouTube channel about AI tools for freelancers. Research 5 competing channels, extract their content patterns, define our positioning, decide the branding direction, design a 30-day content plan, and produce a launch checklist.",
                    "ask_me_about": [
                        "brand voice",
                        "target audience",
                        "content constraints",
                    ],
                    "agents": [
                        {"name": "research"},
                        {"name": "analyst"},
                        {"name": "writer"},
                    ],
                    "require_approval": False,
                },
                {
                    "task": "Research 5 competitors, extract pricing, compare positioning, then propose our launch strategy for a B2B AI note-taking product.",
                    "human_gates": ["pricing", "launch strategy"],
                    "require_approval": False,
                },
                {
                    "task": "Design a secure MVP architecture for a SaaS invoicing app, review auth and billing risks, then produce an implementation roadmap.",
                    "provider_id": "prov_openai_team_primary",
                    "agents": [
                        {"name": "architect"},
                        {"name": "security"},
                    ],
                    "require_approval": True,
                },
            ]
        }
    )

    task: str = Field(..., min_length=3, description="The top-level goal to orchestrate")
    webhook_url: Optional[AnyHttpUrl] = Field(
        None,
        description="HTTPS URL to POST events to (completed, waiting_human, failed)",
    )
    human_gates: Optional[List[str]] = Field(
        None,
        description=(
            "Keywords - matching subtasks are assigned to human instead of AI. "
            "Example: ['pricing', 'review', 'approve']"
        ),
    )
    ask_me_about: Optional[List[str]] = Field(
        None,
        description=(
            "Topics Orchflow should explicitly ask the user about during the run. "
            "Example: ['company details', 'brand voice', 'pricing constraints']"
        ),
    )
    require_approval: bool = Field(
        False,
        description="If True, every subtask pauses for human approval",
    )
    agents: Optional[List[AgentDefinition]] = Field(
        None,
        description="Custom agents for this run",
    )
    provider_id: Optional[str] = Field(
        None,
        description=(
            "Your registered LLM provider ID from POST /api/v1/providers. "
            "Optional for the first 3 managed trial runs, then required on free tier."
        ),
    )

    @field_validator("task")
    @classmethod
    def task_not_whitespace(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Task cannot be empty or whitespace")
        return v.strip()

    @field_validator("human_gates")
    @classmethod
    def gates_not_empty_strings(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        cleaned = [g.strip() for g in v if g.strip()]
        return cleaned if cleaned else None

    @field_validator("ask_me_about")
    @classmethod
    def ask_topics_not_empty_strings(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        cleaned = [topic.strip() for topic in v if topic.strip()]
        return cleaned if cleaned else None

    @field_validator("agents")
    @classmethod
    def empty_agents_to_none(cls, v: Optional[List[AgentDefinition]]) -> Optional[List[AgentDefinition]]:
        if not v:
            return None
        return v

    @field_validator("provider_id")
    @classmethod
    def provider_id_not_whitespace(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip()
        if not v or v.lower() == "string":
            return None
        return v

    @field_validator("webhook_url")
    @classmethod
    def webhook_url_not_private(cls, v: Optional[AnyHttpUrl]) -> Optional[AnyHttpUrl]:
        if v is None or get_settings().allow_private_webhook_hosts:
            return v

        parsed = urlparse(str(v))
        host = (parsed.hostname or "").strip().lower()
        if not host:
            return v

        blocked_names = {"localhost"}
        if host in blocked_names or host.endswith(".local") or host.endswith(".internal"):
            raise ValueError(
                "webhook_url cannot target localhost or private/internal hostnames on this deployment."
            )

        try:
            addr = ip_address(host)
        except ValueError:
            return v

        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_reserved
            or addr.is_multicast
        ):
            raise ValueError(
                "webhook_url cannot target private, loopback, or reserved IP ranges on this deployment."
            )
        return v


class CompleteTaskRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "output": "Target audience: solo freelancers and small agencies. Brand voice: practical, fast-paced, and founder-friendly. Constraint: videos must stay under 90 seconds and avoid showing faces."
            }
        }
    )

    output: str = Field(..., min_length=1, description="Human-provided output for this task")

    @field_validator("output")
    @classmethod
    def output_not_whitespace(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Output cannot be empty or whitespace")
        return v.strip()


class TaskResponse(BaseModel):
    id: str
    name: str
    depends_on: List[str]
    assign_to: Literal["ai", "human"]
    state: Literal["pending", "completed", "failed", "waiting_human"]
    retries: int
    output: Optional[str]
    error: Optional[str]
    agent_used: Optional[str] = None


class RunResponse(BaseModel):
    run_id: str
    task: str
    status: Literal["pending", "running", "waiting_human", "completed", "failed", "cancelled"]
    created_at: datetime
    completed_at: Optional[datetime]
    subtasks: Dict[str, TaskResponse]
    final_output: Optional[str]
    human_gates: Optional[List[str]] = None
    ask_me_about: Optional[List[str]] = None
    require_approval: Optional[bool] = None
    provider_id: Optional[str] = None
    llm_provider: Optional[str] = None


class CreateRunResponse(BaseModel):
    run_id: str
    status: str
    message: str


class AgentTemplateResponse(BaseModel):
    name: str
    description: str
    system_prompt: str
    recommended_model: str
    use_cases: List[str]
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "name": "research",
                "description": "Researches competitors, trends, and source material.",
                "model": "gemini-2.0-flash-lite",
            }
        }
    )
