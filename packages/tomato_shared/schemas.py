from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class EvalTeamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rpm: int | None = Field(default=None, ge=0, le=100_000)
    budget_inr: Decimal | None = Field(default=None, ge=0, le=1_000_000_000)
    token_budget: int | None = Field(default=None, ge=0, le=10_000_000_000)
    blocked_topics: list[str] = Field(default_factory=list, max_length=100)


class AdminTeamCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9_.\- ]+$")
    rpm_limit: int | None = Field(default=60, ge=0, le=100_000)
    budget_inr: Decimal | None = Field(default=Decimal("100"), ge=0, le=1_000_000_000)
    token_budget: int | None = Field(default=None, ge=0, le=10_000_000_000)
    blocked_topics: list[str] = Field(default_factory=list, max_length=100)
    default_strategy: Literal["cheapest", "fastest", "best_quality"] = "cheapest"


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


class PromptCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9_.-]+$")
    description: str = Field(default="", max_length=512)
    system_template: str = Field(min_length=1, max_length=16_000)
    user_template: str | None = Field(default=None, max_length=16_000)
    variables: list[str] | None = Field(default=None, max_length=50)
    model_hint: str | None = Field(default=None, max_length=120)
    activate: bool = True


class PromptPromoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)


class EvalCaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_text: str = Field(min_length=1, max_length=8_000)
    expected_output: str = Field(min_length=1, max_length=4_000)
    variables: dict[str, Any] = Field(default_factory=dict)


class EvalDatasetCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=512)
    cases: list[EvalCaseInput] = Field(min_length=1, max_length=50)


class EvalPromptTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt_slug: str = Field(min_length=1, max_length=120)
    version: int = Field(ge=1)


class EvaluationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: str
    prompt_versions: list[EvalPromptTarget] = Field(min_length=1, max_length=6)
    models: list[str] = Field(min_length=1, max_length=4)


class PublicDemoChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=500)
    model: Literal["auto", "gemini-3.5-flash-lite", "openai/gpt-oss-20b"] = "auto"
    route: str = Field(default="default", min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
