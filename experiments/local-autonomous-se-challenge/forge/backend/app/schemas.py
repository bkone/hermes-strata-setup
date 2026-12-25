"""Pydantic request/response schemas."""

from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel, Field, ConfigDict

USERNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{2,63}$")
ROLE_RE = re.compile(r"^(admin|developer|viewer)$")


class UserCreate(BaseModel):
    username: str = Field(pattern=USERNAME_RE)
    password: str = Field(min_length=10, max_length=256)
    role: str = Field(default="viewer", pattern=ROLE_RE)


class UserUpdate(BaseModel):
    role: str | None = Field(default=None, pattern=ROLE_RE)
    is_active: bool | None = None


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    role: str
    is_active: bool
    created_at: datetime


class LoginRequest(BaseModel):
    username: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class ProjectCreate(BaseModel):
    name: str = Field(min_length=3, max_length=128)
    description: str = Field(default="", max_length=2000)


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=3, max_length=128)
    description: str | None = Field(default=None, max_length=2000)


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    slug: str
    description: str
    owner_id: int
    created_at: datetime


class PipelineCreate(BaseModel):
    name: str = Field(min_length=2, max_length=128, pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    yaml_def: str = Field(max_length=262_144)


class PipelineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    yaml_def: str
    version: int
    updated_at: datetime


class ValidationResponse(BaseModel):
    ok: bool
    errors: list[str]


class RunCreate(BaseModel):
    trigger: str = Field(default="manual", max_length=32)


class TaskRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    task_key: str
    status: str
    attempt: int
    started_at: datetime | None
    finished_at: datetime | None
    exit_code: int | None
    duration_s: int | None
    error: str | None


class RunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    pipeline_id: int
    status: str
    trigger: str
    created_by: int
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None
    task_runs: list[TaskRunRead] = []


class SecretCreate(BaseModel):
    name: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,62}$")
    value: str = Field(min_length=1, max_length=8192)


class SecretRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    created_at: datetime


class ScanReportRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    run_id: int | None
    kind: str
    created_at: datetime
    component_count: int
    finding_counts: dict[str, int]


class MetricsResponse(BaseModel):
    metrics: dict[str, int]
    active_runs: int
    runner: str


class AuditRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    ts: datetime
    actor: str
    action: str
    target: str
    outcome: str
    detail: str


class HealthResponse(BaseModel):
    status: str
    version: str
    database: str


class Message(BaseModel):
    message: str