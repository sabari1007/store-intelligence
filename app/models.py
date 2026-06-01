"""
models.py — Pydantic schemas for events and API responses.
"""
from pydantic import BaseModel, Field
from typing import Optional, List, Any
from datetime import datetime


class EventMetadata(BaseModel):
    queue_depth: Optional[int] = None
    sku_zone: Optional[str] = None
    session_seq: int = 0


class StoreEvent(BaseModel):
    event_id: str
    store_id: str
    camera_id: str
    visitor_id: str
    event_type: str
    timestamp: str
    zone_id: Optional[str] = None
    dwell_ms: int = 0
    is_staff: bool = False
    confidence: float
    metadata: EventMetadata = Field(default_factory=EventMetadata)


class IngestRequest(BaseModel):
    events: List[StoreEvent]


class IngestResponse(BaseModel):
    accepted: int
    rejected: int
    errors: List[dict] = []


class ZoneDwellStat(BaseModel):
    zone_id: str
    avg_dwell_seconds: float
    visit_count: int


class MetricsResponse(BaseModel):
    store_id: str
    date: str
    unique_visitors: int
    conversion_rate: float
    avg_dwell_per_zone: List[ZoneDwellStat]
    queue_depth: int
    abandonment_rate: float
    total_transactions: int
    total_revenue: float


class FunnelStage(BaseModel):
    stage: str
    count: int
    drop_off_pct: float


class FunnelResponse(BaseModel):
    store_id: str
    funnel: List[FunnelStage]


class HeatmapZone(BaseModel):
    zone_id: str
    label: str
    visit_frequency: int
    avg_dwell_seconds: float
    normalised_score: float  # 0–100


class HeatmapResponse(BaseModel):
    store_id: str
    zones: List[HeatmapZone]
    data_confidence: bool  # False if < 20 sessions


class Anomaly(BaseModel):
    anomaly_id: str
    type: str
    severity: str  # INFO / WARN / CRITICAL
    description: str
    suggested_action: str
    detected_at: str
    zone_id: Optional[str] = None


class AnomalyResponse(BaseModel):
    store_id: str
    anomalies: List[Anomaly]


class StoreHealth(BaseModel):
    store_id: str
    status: str  # OK / STALE_FEED / NO_DATA
    last_event_at: Optional[str]
    lag_minutes: Optional[float]
    event_count: int


class HealthResponse(BaseModel):
    service: str
    status: str
    stores: List[StoreHealth]
    db_status: str
    uptime_seconds: float
    checked_at: str
