"""
Event schema + emission helpers.
Produces structured JSONL events conforming to the challenge schema.
"""

import uuid
import json
from datetime import datetime, timezone
from typing import Optional


EVENT_TYPES = {
    "ENTRY", "EXIT", "ZONE_ENTER", "ZONE_EXIT",
    "ZONE_DWELL", "BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON", "REENTRY"
}

STORE_ID = "STORE_BLR_002"


def _ts(clip_start_dt: datetime, frame_idx: int, fps: float) -> str:
    """Convert frame index + clip start datetime to ISO-8601 UTC string."""
    offset_seconds = frame_idx / fps
    ts = clip_start_dt.timestamp() + offset_seconds
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_event(
    camera_id: str,
    visitor_id: str,
    event_type: str,
    clip_start_dt: datetime,
    frame_idx: int,
    fps: float,
    zone_id: Optional[str] = None,
    dwell_ms: int = 0,
    is_staff: bool = False,
    confidence: float = 1.0,
    queue_depth: Optional[int] = None,
    sku_zone: Optional[str] = None,
    session_seq: int = 0,
) -> dict:
    assert event_type in EVENT_TYPES, f"Unknown event_type: {event_type}"
    return {
        "event_id": str(uuid.uuid4()),
        "store_id": STORE_ID,
        "camera_id": camera_id,
        "visitor_id": visitor_id,
        "event_type": event_type,
        "timestamp": _ts(clip_start_dt, frame_idx, fps),
        "zone_id": zone_id,
        "dwell_ms": int(dwell_ms),
        "is_staff": bool(is_staff),  # Convert numpy.bool_ to Python bool
        "confidence": round(float(confidence), 4),
        "metadata": {
            "queue_depth": queue_depth,
            "sku_zone": sku_zone,
            "session_seq": int(session_seq),
        }
    }


def write_events(events: list[dict], output_path: str):
    """Append events to a JSONL file."""
    with open(output_path, "a") as f:
        for ev in events:
            f.write(json.dumps(ev) + "\n")


def load_events(path: str) -> list[dict]:
    events = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                events.append(json.loads(line))
    return events
