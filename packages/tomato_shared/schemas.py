from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class EvalTeamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rpm: int | None = Field(default=None, gt=0, le=100_000)
    budget_inr: float | None = Field(default=None, gt=0, le=1_000_000_000)
    blocked_topics: list[str] = Field(default_factory=list, max_length=100)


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
