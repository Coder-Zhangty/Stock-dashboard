from typing import Literal

from pydantic import Field, JsonValue, model_validator

from app.schemas.cloud_workspace import Contract

EntityType = Literal["WORKSPACE", "DRAWING", "WATCHLIST", "WATCH_GROUP", "SCRIPT", "PREFERENCES", "AI_PROFILE", "PLAYBOOK"]


class Operation(Contract):
    operation_id: str = Field(pattern=r"^[A-Za-z0-9_-]{16,90}$")
    entity_type: EntityType
    entity_id: str = Field(min_length=1, max_length=280)
    base_revision: int = Field(ge=0, le=9_007_199_254_740_991)
    changes: dict[str, JsonValue] = Field(default_factory=dict, max_length=32)
    delete: bool = False

    @model_validator(mode="after")
    def verify_operation(self):
        if bool(self.changes) == self.delete:
            raise ValueError("Supply changed fields or a deletion")
        return self


class Push(Contract):
    operations: list[Operation] = Field(min_length=1, max_length=50)


class Entity(Contract):
    entity_type: EntityType
    entity_id: str
    revision: int
    cursor: int
    updated_at: int
    updated_by_device: str | None
    is_deleted: bool
    payload: dict[str, JsonValue] | None


class OperationResult(Contract):
    operation_id: str
    status: Literal["applied", "conflict", "rejected"]
    entity: Entity | None = None
    conflicting_fields: list[str] = Field(default_factory=list)
    reason: str | None = None


class PushResult(Contract):
    cursor: int
    results: list[OperationResult]


class PullResult(Contract):
    cursor: int
    has_more: bool
    entities: list[Entity]
