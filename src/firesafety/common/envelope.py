"""Common message envelope (docs/MQTT_CONTRACTS.md §2)."""

import uuid
from datetime import UTC, datetime
from typing import Any

import uuid_utils
from pydantic import BaseModel, ConfigDict, Field, field_validator

SCHEMA_VER = "1"


class StrictModel(BaseModel):
    """Base for every payload part: unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")


class Envelope(StrictModel):
    msg_id: str
    ts: str
    sim_time: float
    run_id: str
    src: str
    schema_ver: str = SCHEMA_VER

    @field_validator("msg_id")
    @classmethod
    def _msg_id_is_uuid(cls, value: str) -> str:
        # Python producers send UUIDv7; the browser dashboard sends UUIDv4. Any UUID is accepted.
        uuid.UUID(value)
        return value


class Measurement(Envelope):
    """Envelope of measurement payloads (readers, statuses)."""

    quality: float = Field(default=1.0, ge=0.0, le=1.0)


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_envelope_fields(src: str, sim_time: float, run_id: str) -> dict[str, Any]:
    """Envelope fields for a new message: fresh UUIDv7, current wall-clock time, schema version."""
    return {
        "msg_id": str(uuid_utils.uuid7()),
        "ts": utc_now_iso(),
        "sim_time": sim_time,
        "run_id": run_id,
        "src": src,
        "schema_ver": SCHEMA_VER,
    }


def make[M: Envelope](model: type[M], *, src: str, sim_time: float, run_id: str, **fields: Any) -> M:
    """Build a message of type `model` with a filled envelope."""
    return model(**new_envelope_fields(src, sim_time, run_id), **fields)
