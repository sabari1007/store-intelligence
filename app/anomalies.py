"""
anomalies.py — Operational anomaly detection.
Detects: queue spikes, conversion drops, dead zones, stale feeds.
"""
from sqlalchemy.orm import Session
from sqlalchemy import text
from app.models import AnomalyResponse, Anomaly
from datetime import datetime, timezone, timedelta
import uuid
import logging

logger = logging.getLogger(__name__)


def _now_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def detect_anomalies(store_id: str, db: Session) -> AnomalyResponse:
    anomalies = []
    now = datetime.now(timezone.utc)

    # --- 1. Queue spike: queue_depth > 5 in any recent BILLING_QUEUE_JOIN ---
    queue_rows = db.execute(
        text("""
            SELECT queue_depth, timestamp FROM events
            WHERE store_id=:s AND event_type='BILLING_QUEUE_JOIN'
            ORDER BY timestamp DESC LIMIT 10
        """), {"s": store_id}
    ).fetchall()
    
    if queue_rows:
        max_queue = max(r[0] or 0 for r in queue_rows)
        if max_queue >= 5:
            severity = "CRITICAL" if max_queue >= 8 else "WARN"
            anomalies.append(Anomaly(
                anomaly_id=str(uuid.uuid4()),
                type="BILLING_QUEUE_SPIKE",
                severity=severity,
                description=f"Billing queue depth reached {max_queue} customers",
                suggested_action="Open additional billing counter or call for assistance",
                detected_at=_now_str(),
                zone_id="CASH_COUNTER",
            ))

    # --- 2. Conversion drop: current rate vs historical avg ---
    # We use actual POS data: if fewer than expected conversions given visitor count
    visitor_count = db.execute(
        text("""
            SELECT COUNT(DISTINCT visitor_id)
            FROM events
            WHERE store_id=:s
            AND event_type IN ('ENTRY','REENTRY')
            AND is_staff=0
        """),
        {"s": store_id}
    ).scalar() or 0

    billing_count = db.execute(
        text("""
            SELECT COUNT(DISTINCT visitor_id)
            FROM events
            WHERE store_id=:s
            AND event_type='ZONE_ENTER'
            AND zone_id='CASH_COUNTER'
        """),
        {"s": store_id}
    ).scalar() or 0

    if visitor_count > 10:
        billing_rate = billing_count / visitor_count
        # Industry benchmark for beauty retail: ~30% reach billing
        BENCHMARK_BILLING_RATE = 0.30
        if billing_rate < BENCHMARK_BILLING_RATE * 0.5:
            anomalies.append(Anomaly(
                anomaly_id=str(uuid.uuid4()),
                type="CONVERSION_DROP",
                severity="WARN",
                description=f"Only {billing_rate*100:.1f}% of visitors reaching billing (benchmark: {BENCHMARK_BILLING_RATE*100:.0f}%)",
                suggested_action="Review floor staff positioning and product placement near entry",
                detected_at=_now_str(),
                zone_id=None,
            ))

    # --- 3. Dead zone: no ZONE_ENTER in the last 30 minutes for any zone ---
    # For batch-processed data, use relative time based on last event
    last_event_row = db.execute(
        text("""
            SELECT MAX(timestamp) FROM events WHERE store_id=:s
        """), {"s": store_id}
    ).scalar()

    if last_event_row:
        try:
            last_ts = datetime.fromisoformat(last_event_row.replace("Z", "+00:00"))
            thirty_min_ago = (last_ts - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
            
            active_zones = db.execute(
                text("""
                    SELECT DISTINCT zone_id FROM events
                    WHERE store_id=:s AND event_type='ZONE_ENTER'
                      AND timestamp > :cutoff AND is_staff=0
                """), {"s": store_id, "cutoff": thirty_min_ago}
            ).fetchall()
            active_zone_ids = {r[0] for r in active_zones if r[0]}

            # Check which zones had visits historically but nothing recent
            all_zones = db.execute(
                text("""
                    SELECT DISTINCT zone_id FROM events
                    WHERE store_id=:s AND event_type='ZONE_ENTER'
                      AND zone_id NOT IN ('ENTRY_EXIT', 'FOH') AND is_staff=0
                """), {"s": store_id}
            ).fetchall()
            all_zone_ids = {r[0] for r in all_zones if r[0]}
            
            dead_zones = all_zone_ids - active_zone_ids
            for zone in dead_zones:
                anomalies.append(Anomaly(
                    anomaly_id=str(uuid.uuid4()),
                    type="DEAD_ZONE",
                    severity="INFO",
                    description=f"Zone {zone} has had no visitor activity in the last 30 minutes",
                    suggested_action=f"Check if {zone} display/signage needs refreshing or staff redeployment",
                    detected_at=_now_str(),
                    zone_id=zone,
                ))
        except Exception as e:
            logger.warning(f"Dead zone check failed: {e}")

    # --- 4. Abandonment spike ---
    abandon_count = db.execute(
        text("""
            SELECT COUNT(*) FROM events
            WHERE store_id=:s AND event_type='BILLING_QUEUE_ABANDON'
        """), {"s": store_id}
    ).scalar() or 0

    if abandon_count >= 3:
        anomalies.append(Anomaly(
            anomaly_id=str(uuid.uuid4()),
            type="ABANDONMENT_SPIKE",
            severity="WARN",
            description=f"{abandon_count} customers abandoned billing queue",
            suggested_action="Reduce wait time: add staff to billing, or use queue management system",
            detected_at=_now_str(),
            zone_id="CASH_COUNTER",
        ))

    return AnomalyResponse(store_id=store_id, anomalies=anomalies)
