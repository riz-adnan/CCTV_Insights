from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class StoreCredentials(BaseModel):
    store_name: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=128)


class StorePublic(BaseModel):
    id: str
    store_name: str
    created_at: datetime


class AuthResponse(BaseModel):
    store: StorePublic
    message: str


class UploadedVideo(BaseModel):
    camera: str
    filename: str
    stored_filename: str
    content_type: str
    size: int


class UploadResponse(BaseModel):
    upload_id: str
    store_id: str
    upload_date: str
    videos: list[UploadedVideo]
    message: str


class EventType(str, Enum):
    ENTRY = "ENTRY"
    EXIT = "EXIT"
    ZONE_ENTER = "ZONE_ENTER"
    ZONE_EXIT = "ZONE_EXIT"
    ZONE_DWELL = "ZONE_DWELL"
    BILLING_QUEUE_JOIN = "BILLING_QUEUE_JOIN"
    BILLING_QUEUE_ABANDON = "BILLING_QUEUE_ABANDON"
    REENTRY = "REENTRY"


class EventMetadata(BaseModel):
    queue_depth: int | None = Field(default=None, ge=0)
    sku_zone: str | None = None
    session_seq: int | None = Field(default=None, ge=0)


class StoreEvent(BaseModel):
    event_id: str = Field(min_length=1, max_length=128)
    store_id: str = Field(min_length=1, max_length=128)
    camera_id: str = Field(min_length=1, max_length=128)
    visitor_id: str = Field(min_length=1, max_length=128)
    event_type: EventType
    timestamp: datetime
    zone_id: str | None = Field(default=None, max_length=128)
    dwell_ms: int | None = Field(default=None, ge=0)
    is_staff: bool = False
    confidence: float = Field(ge=0.0, le=1.0)
    metadata: EventMetadata = Field(default_factory=EventMetadata)

    @field_validator("timestamp")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise ValueError("timestamp must include timezone information")

        return value

    def to_mongo(self) -> dict[str, Any]:
        payload = self.model_dump(mode="python")
        payload["event_type"] = self.event_type.value
        payload["metadata"] = self.metadata.model_dump(mode="python")
        return payload


class EventIngestResponse(BaseModel):
    inserted: int
    duplicates: int
    failed: int
    errors: list[dict[str, Any]]


class MetricsResponse(BaseModel):
    unique_visitors: int
    conversion_rate: float
    avg_dwell_per_zone: dict[str, float]
    current_queue_depth: int
    abandonment_rate: float


class FunnelResponse(BaseModel):
    entries: int
    zone_visits: int
    billing_queue: int
    purchases: int
    dropoff_percentages: dict[str, float]


class HeatmapZone(BaseModel):
    zone_id: str
    visit_count: int
    avg_dwell_ms: float
    normalized_score: float
    data_confidence: str


class Anomaly(BaseModel):
    type: str
    severity: str
    message: str
    suggested_action: str
