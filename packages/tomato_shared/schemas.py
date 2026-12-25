from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class EvalTeamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rpm: int | None = Field(default=None, ge=0, le=100_000)
    budget_inr: Decimal | None = Field(default=None, ge=0, le=1_000_000_000)
    token_budget: int | None = Field(default=None, ge=0, le=10_000_000_000)
    blocked_topics: list[str] = Field(default_factory=list, max_length=100)


class GovernanceUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rpm_limit: int | None = Field(default=None, ge=0, le=100_000)
    budget_inr: Decimal | None = Field(default=None, ge=0, le=1_000_000_000)
    token_budget: int | None = Field(default=None, ge=0, le=10_000_000_000)
    blocked_topics: list[str] | None = Field(default=None, max_length=100)


class RoutingPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    route: str = Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9_.-]+$")
    strategy: Literal["cheapest", "fastest", "best_quality"]
    quality_scores: dict[
        Literal["gemini", "groq"], Annotated[float, Field(ge=0, le=1)]
    ] = Field(default_factory=dict)


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="allow")

    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = None


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = "auto"
    messages: list[ChatMessage] = Field(min_length=1, max_length=512)
    stream: bool = False

    def provider_payload(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)
