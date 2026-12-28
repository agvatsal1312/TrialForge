"""Shared FastAPI dependencies (persona attribution seam)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from fastapi import Header, HTTPException


class Persona(StrEnum):
    CLINICAL_DATA_MANAGER = "Clinical Data Manager"
    CLINICAL_MEDICAL_EXPERT = "Clinical / Medical Expert"
    CENTRAL_MONITOR = "Central Monitor"
    STATISTICIAN = "Statistician"
    TRIAL_LEAD = "Trial Lead"
    VENDOR_MANAGER = "Vendor Manager"


@dataclass(frozen=True)
class Actor:
    actor_id: str
    persona: Persona


def get_current_actor(
    x_trialforge_persona: str | None = Header(default=None, alias="X-TrialForge-Persona"),
) -> Actor:
    """Validate optional persona header (no login wall in hackathon prototype)."""
    if x_trialforge_persona is None or not x_trialforge_persona.strip():
        return Actor(actor_id="demo-user", persona=Persona.CLINICAL_DATA_MANAGER)
    raw = x_trialforge_persona.strip()
    try:
        persona = Persona(raw)
    except ValueError as exc:
        valid = [p.value for p in Persona]
        raise HTTPException(
            status_code=400,
            detail=f"Unknown X-TrialForge-Persona {raw[:64]!r}. Allowed: {valid}",
        ) from exc
    return Actor(actor_id="demo-user", persona=persona)
