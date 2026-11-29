"""Typed contracts for everything the LLM returns (audit C6 / "loose JSON parsing").

The LLM proposes; these schemas and the code around them decide. Anything that fails
validation is dropped and the job state stays exactly where it was.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

_SID = re.compile(r"^F[1-5]$")


def _sid(v):
    if v is None:
        return None
    v = str(v).strip().upper()
    return v if _SID.match(v) else None


class Branch(BaseModel):
    say: str = Field(min_length=1, max_length=300)
    phase: Literal["diagnose", "guide"] = "diagnose"
    fix: str | None = None
    expects: Literal["yes_no", "open", "done"] = "open"

    @field_validator("say", mode="before")
    @classmethod
    def _strip(cls, v):
        return str(v).strip() if v is not None else v

    @field_validator("fix", mode="before")
    @classmethod
    def _fix(cls, v):
        return _sid(v)


class Decision(BaseModel):
    phase: Literal["diagnose", "guide"] = "diagnose"
    fix: str | None = None
    expects: Literal["yes_no", "open"] = "open"
    yes: Branch | None = None
    no: Branch | None = None
    diagnosis: str = Field(default="", max_length=300)
    vehicle_model: str | None = Field(default=None, max_length=60)
    custom_steps: list[str] | None = None
    # Guide phase only: the reported result of the current step is as expected (go to the next step) /
    # the report shows this fix is wrong (leave it). Without fix_wrong the app never drops the fix.
    step_ok: bool = False
    fix_wrong: bool = False
    # What the mechanic is working on: in scope (a two-wheeler / an AC), out of scope (e.g. a car), or unknown.
    domain: Literal["in_scope", "out_of_scope", "unknown"] = "unknown"

    @field_validator("fix", mode="before")
    @classmethod
    def _fix(cls, v):
        return _sid(v)

    @field_validator("domain", mode="before")
    @classmethod
    def _domain(cls, v):
        v = str(v or "").strip().lower().replace("-", "_").replace(" ", "_")
        return v if v in ("in_scope", "out_of_scope") else "unknown"

    @field_validator("step_ok", "fix_wrong", mode="before")
    @classmethod
    def _flag(cls, v):
        return v is True or str(v).strip().lower() in ("true", "yes", "1")

    @field_validator("diagnosis", mode="before")
    @classmethod
    def _diag(cls, v):
        return str(v or "")[:300]

    @field_validator("vehicle_model", mode="before")
    @classmethod
    def _model(cls, v):
        return None if v in (None, "", "null", "unknown") else str(v)[:60]

    @field_validator("yes", "no", mode="before")
    @classmethod
    def _branch(cls, v):
        if not isinstance(v, dict):
            return None
        try:
            return Branch.model_validate(v)
        except ValidationError:
            return None  # one bad branch only disables the fast path

    @field_validator("custom_steps", mode="before")
    @classmethod
    def _steps(cls, v):
        if not isinstance(v, list):  # a string here would be iterated character by character
            return None
        steps = [str(s).strip() for s in v if isinstance(s, str) and 3 <= len(s.strip()) <= 200]
        return steps[:6] or None


class BranchPair(BaseModel):
    yes: Branch
    no: Branch


class CapturedPart(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    price: int | None = Field(default=None, ge=0, le=100000)

    @field_validator("price", mode="before")
    @classmethod
    def _price(cls, v):
        if v in (None, "", "null"):
            return None
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return None


class CapturedFix(BaseModel):
    symptom: str = Field(min_length=3, max_length=300)
    symptom_aliases: str = Field(default="", max_length=300)
    cause: str = Field(min_length=3, max_length=300)
    checks: list[str] = Field(default_factory=list, max_length=4)
    steps: list[str] = Field(min_length=1, max_length=8)
    parts: list[CapturedPart] = Field(default_factory=list, max_length=5)
    safety_tags: list[Literal["fuel", "battery", "hot_engine", "mains", "refrigerant"]] = Field(default_factory=list)

    @field_validator("checks", "steps", mode="before")
    @classmethod
    def _texts(cls, v):
        if not isinstance(v, list):
            return []
        return [str(s).strip()[:200] for s in v if isinstance(s, str) and s.strip()][:8]

    @field_validator("parts", mode="before")
    @classmethod
    def _parts(cls, v):
        return [p for p in v if isinstance(p, dict) and p.get("name")][:5] if isinstance(v, list) else []

    @field_validator("safety_tags", mode="before")
    @classmethod
    def _tags(cls, v):
        allowed = {"fuel", "battery", "hot_engine", "mains", "refrigerant"}
        return [t for t in v if t in allowed] if isinstance(v, list) else []


def parse_decision(data: dict | None) -> Decision | None:
    if not isinstance(data, dict):
        return None
    try:
        return Decision.model_validate(data)
    except ValidationError:
        return None
