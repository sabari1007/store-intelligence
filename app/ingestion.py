"""
ingestion.py — Ingest, validate, and deduplicate events.
Idempotent by event_id (primary key).
"""
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from app.database import EventRecord
from app.models import StoreEvent
from typing import List
import logging

logger = logging.getLogger(__name__)

VALID_EVENT_TYPES = {
    "ENTRY", "EXIT", "ZONE_ENTER", "ZONE_EXIT",
    "ZONE_DWELL", "BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON", "REENTRY"
}


def validate_event(ev: StoreEvent) -> List[str]:
    errors = []
    if ev.event_type not in VALID_EVENT_TYPES:
        errors.append(f"Invalid event_type: {ev.event_type}")
    if not ev.event_id or len(ev.event_id) < 8:
        errors.append("event_id too short or missing")
    if not ev.visitor_id:
        errors.append("visitor_id missing")
    if not ev.store_id:
        errors.append("store_id missing")
    if not (0.0 <= ev.confidence <= 1.0):
        errors.append(f"confidence out of range: {ev.confidence}")
    return errors


def ingest_events(events: List[StoreEvent], db: Session) -> dict:
    accepted = 0
    rejected = 0
    error_details = []

    for ev in events:
        errs = validate_event(ev)
        if errs:
            rejected += 1
            error_details.append({"event_id": ev.event_id, "errors": errs})
            continue

        record = EventRecord(
            event_id=ev.event_id,
            store_id=ev.store_id,
            camera_id=ev.camera_id,
            visitor_id=ev.visitor_id,
            event_type=ev.event_type,
            timestamp=ev.timestamp,
            zone_id=ev.zone_id,
            dwell_ms=ev.dwell_ms,
            is_staff=ev.is_staff,
            confidence=ev.confidence,
            queue_depth=ev.metadata.queue_depth if ev.metadata else None,
            sku_zone=ev.metadata.sku_zone if ev.metadata else None,
            session_seq=ev.metadata.session_seq if ev.metadata else 0,
        )

        try:
            db.add(record)
            db.flush()  # flush to catch PK conflict early
            accepted += 1
        except IntegrityError:
            db.rollback()
            # Idempotent: duplicate event_id is silently ignored (already processed)
            accepted += 1  # count as accepted since it's a valid duplicate
        except Exception as e:
            db.rollback()
            rejected += 1
            error_details.append({"event_id": ev.event_id, "errors": [str(e)]})

    db.commit()
    return {"accepted": accepted, "rejected": rejected, "errors": error_details}
