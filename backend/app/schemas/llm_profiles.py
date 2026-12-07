from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, SecretStr, StringConstraints, field_validator

from app.schemas.cloud_workspace import Contract

Protocol = Literal["openai_compatible", "anthropic_messages", "gemini_native", "openai_responses"]
RouteMode = Literal["AUTO", "SERVER_PROXY", "CLIENT_DIRECT"]
Role = Literal["chart_agent", "multi_agent_debate", "autopilot_daemon", "company_research"]
Capability = Literal["tools", "reasoning", "vision"]
ModelID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[^\s\x00-\x1f\x7f]+$")]


class ModelItem(Contract):
    id: ModelID
    displayName: str | None = Field(default=None, max_length=128)
    capabilities: list[Capability] = Field(default_factory=list, max_length=3)


class ProfileInput(Contract):
    profileName: str = Field(min_length=1, max_length=64)
    color: str = Field(default="#2962FF", pattern=r"^#[0-9A-Fa-f]{6}$")
    protocol: Protocol = "openai_compatible"
    baseUrl: str = Field(min_length=1, max_length=1500)
    routeMode: RouteMode = "AUTO"
    timeoutSeconds: int = Field(default=30, ge=2, le=90)
    models: list[ModelItem] = Field(default_factory=list, max_length=200)
    apiKeys: list[SecretStr] | None = Field(default=None, max_length=20)
    customHeaders: dict[str, SecretStr] | None = Field(default=None, max_length=24)
    revision: int | None = Field(default=None, ge=1)

    @field_validator("models")
    @classmethod
    def unique(cls, models):
        if len({model.id for model in models}) != len(models):
            raise ValueError("Models must have unique IDs")
        return models


class Choice(Contract):
    profileId: UUID
    model: ModelID


class Preferences(Contract):
    routingMode: Literal["SINGLE", "ROLE_BASED"] = "SINGLE"
    primary: Choice | None = None
    fallback: Choice | None = None
    roles: dict[Role, Choice] = Field(default_factory=dict, max_length=3)
    debateDepth: Literal["SINGLE", "STANDARD_3", "DEEP_4"] = "SINGLE"
    reportStructure: Literal["CONCISE", "STANDARD", "INSTITUTIONAL"] = "STANDARD"
    autoApplyDrawings: bool = True
    injectPersonalPlaybook: bool = True
    analysisConfigured: bool = False
    revision: int = Field(default=0, ge=0)


class Probe(Contract):
    profileId: UUID
    model: ModelID | None = None


class DeviceHealth(Contract):
    revision: int = Field(ge=1)
    model: ModelID
    ok: bool
    status: int | None = Field(default=None, ge=100, le=599)
    latencyMs: int | None = Field(default=None, ge=0, le=2_000_000)
    supportsToolCalling: bool | None = None


class SecretProof(Contract):
    password: SecretStr = Field(min_length=1, max_length=256)
    totp: str = Field(default="", pattern=r"^(?:[0-9]{6})?$")


class PasskeyProof(Contract):
    challenge: str = Field(min_length=16, max_length=128)
    credential: dict
