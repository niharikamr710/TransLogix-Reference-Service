from typing import Annotated, Literal
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,96}$")]
Hub = Literal["BLR", "MAA", "HYD", "BOM", "PNQ", "DEL"]
Cargo = Literal["industrial", "automobile", "pharma", "consumer", "ecommerce"]
Fault = Literal["cooling", "electrical", "unknown"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Report(Contract):
    event_id: Key
    vehicle_id: Key
    occurred: AwareDatetime
    kind: Literal["driver", "technician", "repair", "incident", "alert", "customer"]
    text: str = Field(min_length=1, max_length=4000)
    distance_km: float | None = Field(default=None, ge=0)
    ambient_c: float | None = None
    load_kg: float | None = Field(default=None, ge=0)


class Vehicle(Contract):
    hub: Hub
    platform: Key
    coolant_limit: float


class Snapshot(Contract):
    captured: AwareDatetime
    trip_id: Key
    route_id: Key
    cargo: Cargo
    coolant_c: float | None = None
    cargo_c: float | None = None
    cargo_min_c: float | None = None
    cargo_max_c: float | None = None
    eta: AwareDatetime | None = None
    deadline: AwareDatetime | None = None


class Source(Contract):
    id: Key
    kind: Literal["history", "manual"]
    text: str = Field(min_length=1, max_length=3000)
    fault: Literal["cooling", "electrical"]
    platform: Key
    hub: Hub | None = None
    cargo: Cargo | None = None
    vehicle_id: Key | None = None
    observed: AwareDatetime | None = None
    severity: Literal["routine", "urgent", "critical"] | None = None
    revision: Key | None = None
    section: str | None = Field(default=None, max_length=160)


class Finding(Contract):
    observation: str
    refs: list[str] = Field(min_length=1)


class Triage(Contract):
    event_id: Key
    vehicle_id: Key
    hub: Hub
    cargo: Cargo | None
    fault: Fault
    confidence: Literal["low", "moderate", "corroborated"]
    priority: Literal["routine", "urgent", "critical"]
    findings: list[Finding]
    related_records: list[Key]
    manual_sections: list[Source]
    missing: list[str]
    maintenance_queue: Literal["technician_triage", "cooling_inspection", "electrical_inspection"]
    dispatch_alert: bool
    approval_actions: list[Literal["review_cargo_transfer", "review_vehicle_grounding",
                                  "review_roadside_assistance", "review_delivery_replan"]]


class Decision(Contract):
    action: Literal["review_cargo_transfer", "review_vehicle_grounding",
                    "review_roadside_assistance", "review_delivery_replan"]
    approved: bool
    reason: str = Field(min_length=1, max_length=500)
