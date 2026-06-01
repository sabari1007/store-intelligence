"""
health.py — Service health and per-store feed status.
"""
from sqlalchemy.orm import Session
from sqlalchemy import text
from app.models import HealthResponse, StoreHealth
from datetime import datetime, timezone, timedelta
import time

_start_time = time.time()
STALE_THRESHOLD_MINUTES = 10


def get_health(db: Session) -> HealthResponse:
    now = datetime.now(timezone.utc)
    checked_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    uptime = time.time() - _start_time

    # Get all stores with events
    store_rows = db.execute(
        text("""
            SELECT store_id, MAX(timestamp) as last_event, COUNT(*) as cnt
            FROM events GROUP BY store_id
        """)
    ).fetchall()

    db_status = "OK"
    store_healths = []

    for row in store_rows:
        sid, last_ts_str, cnt = row
        if last_ts_str:
            try:
                last_ts = datetime.fromisoformat(last_ts_str.replace("Z", "+00:00"))
                lag = (now - last_ts).total_seconds() / 60
                if lag > STALE_THRESHOLD_MINUTES:
                    status = "STALE_FEED"
                else:
                    status = "OK"
                store_healths.append(StoreHealth(
                    store_id=sid,
                    status=status,
                    last_event_at=last_ts_str,
                    lag_minutes=round(lag, 1),
                    event_count=cnt,
                ))
            except Exception:
                store_healths.append(StoreHealth(
                    store_id=sid, status="ERROR",
                    last_event_at=last_ts_str, lag_minutes=None, event_count=cnt
                ))
        else:
            store_healths.append(StoreHealth(
                store_id=sid, status="NO_DATA",
                last_event_at=None, lag_minutes=None, event_count=0
            ))

    if not store_healths:
        store_healths.append(StoreHealth(
            store_id="STORE_BLR_002",
            status="NO_DATA",
            last_event_at=None,
            lag_minutes=None,
            event_count=0,
        ))

    overall = "OK" if all(s.status == "OK" for s in store_healths) else "DEGRADED"

    return HealthResponse(
        service="store-intelligence-api",
        status=overall,
        stores=store_healths,
        db_status=db_status,
        uptime_seconds=round(uptime, 1),
        checked_at=checked_at,
    )
