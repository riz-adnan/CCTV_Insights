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
    status: str = "success"
    videos_uploaded: int | None = None
    pos_file_uploaded: bool = False
    transactions_loaded: int = 0
    warnings: list[str] = Field(default_factory=list)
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
    entry_count: int | None = Field(default=None, ge=0)
    crossing_direction: str | None = None
    source_crossing: str | None = None
    brand: str | None = None
    category: str | None = None
    zone_name: str | None = None
    vision_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    appearance_distance: float | None = Field(default=None, ge=0.0)
    staff_uniform_match: str | None = None


class ZoneStatus(str, Enum):
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    OVERRIDDEN = "OVERRIDDEN"
    AUTO_APPROVED = "AUTO_APPROVED"


class ZoneRecord(BaseModel):
    zone_id: str = Field(min_length=1, max_length=128)
    store_id: str = Field(min_length=1, max_length=128)
    camera_id: str | None = Field(default=None, max_length=128)
    snapshot_url: str
    ai_name: str = Field(min_length=1, max_length=128)
    ai_category: str = Field(min_length=1, max_length=128)
    ai_confidence: float = Field(ge=0.0, le=1.0)
    ai_reasoning: str | None = None
    final_name: str | None = Field(default=None, max_length=128)
    final_category: str | None = Field(default=None, max_length=128)
    status: ZoneStatus = ZoneStatus.PENDING_REVIEW
    created_at: datetime
    updated_at: datetime

    def to_mongo(self) -> dict[str, Any]:
        payload = self.model_dump(mode="python")
        payload["status"] = self.status.value
        return payload


class ZoneReviewItem(BaseModel):
    zone_id: str
    snapshot_url: str
    ai_name: str
    ai_category: str
    ai_confidence: float
    ai_reasoning: str | None = None
    final_name: str | None = None
    final_category: str | None = None
    status: ZoneStatus
    effective_name: str
    effective_category: str


class ZoneConfirmation(BaseModel):
    zone_id: str = Field(min_length=1, max_length=128)
    final_name: str = Field(min_length=1, max_length=128)
    final_category: str = Field(min_length=1, max_length=128)


class ZoneIngestResponse(BaseModel):
    upserted: int
    failed: int
    errors: list[dict[str, Any]]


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
    zone_name: str | None = None
    zone_category: str | None = None
    visit_count: int
    avg_dwell_ms: float
    normalized_score: float
    data_confidence: str


class Anomaly(BaseModel):
    type: str
    severity: str
    message: str
    suggested_action: str
