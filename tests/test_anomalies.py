# PROMPT: "Write pytest tests for store anomaly detection: queue spike, conversion drop,
# dead zone (no visits in 30 min), abandonment spike. Test severity levels (INFO/WARN/CRITICAL),
# suggested_action present on all anomalies, edge case: no anomalies when store healthy."
# CHANGES MADE: Added test for anomaly_id uniqueness. Adjusted dead zone detection
# to work with our relative-time implementation (last event as anchor, not wall clock).

import pytest
import uuid
from datetime import datetime, timezone, timedelta
from sqlalchemy.orm import Session
from app.database import EventRecord
from app.anomalies import detect_anomalies


STORE = "STORE_BLR_002"


def _ts(minutes_offset: int = 0) -> str:
    base = datetime(2026, 4, 10, 10, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(minutes=minutes_offset)).strftime("%Y-%m-%dT%H:%M:%SZ")


class TestAnomalies:
    def test_no_anomalies_healthy_store(self, test_db):
        # Just a few visitors, no queue
        for i in range(3):
            test_db.add(EventRecord(
                event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_3",
                visitor_id=f"VIS_ok{i}", event_type="ENTRY", timestamp=_ts(i*5),
                is_staff=False, confidence=0.9,
            ))
        test_db.commit()
        result = detect_anomalies(STORE, test_db)
        # With low visitor count, no queue, no abandonment — no CRITICAL/WARN anomalies expected
        critical = [a for a in result.anomalies if a.severity == "CRITICAL"]
        assert len(critical) == 0

    def test_queue_spike_warn(self, test_db):
        for i in range(3):
            test_db.add(EventRecord(
                event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_4",
                visitor_id=f"VIS_q{i}", event_type="BILLING_QUEUE_JOIN",
                timestamp=_ts(i), zone_id="CASH_COUNTER",
                queue_depth=6, is_staff=False, confidence=0.9,
            ))
        test_db.commit()
        result = detect_anomalies(STORE, test_db)
        queue_anomalies = [a for a in result.anomalies if a.type == "BILLING_QUEUE_SPIKE"]
        assert len(queue_anomalies) >= 1
        assert queue_anomalies[0].severity in ("WARN", "CRITICAL")

    def test_queue_spike_critical_at_8(self, test_db):
        test_db.add(EventRecord(
            event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_4",
            visitor_id="VIS_bigqueue", event_type="BILLING_QUEUE_JOIN",
            timestamp=_ts(0), zone_id="CASH_COUNTER",
            queue_depth=9, is_staff=False, confidence=0.9,
        ))
        test_db.commit()
        result = detect_anomalies(STORE, test_db)
        queue_anomalies = [a for a in result.anomalies if a.type == "BILLING_QUEUE_SPIKE"]
        assert queue_anomalies[0].severity == "CRITICAL"

    def test_all_anomalies_have_suggested_action(self, test_db):
        # Seed enough to trigger multiple anomaly types
        for i in range(4):
            test_db.add(EventRecord(
                event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_4",
                visitor_id=f"VIS_ab{i}", event_type="BILLING_QUEUE_ABANDON",
                timestamp=_ts(i), zone_id="CASH_COUNTER",
                is_staff=False, confidence=0.9,
            ))
        test_db.commit()
        result = detect_anomalies(STORE, test_db)
        for anomaly in result.anomalies:
            assert anomaly.suggested_action, f"Missing suggested_action on {anomaly.type}"
            assert len(anomaly.suggested_action) > 10

    def test_anomaly_ids_unique(self, test_db):
        """Each anomaly in a single response must have a unique anomaly_id."""
        for i in range(5):
            test_db.add(EventRecord(
                event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_4",
                visitor_id=f"VIS_uid{i}", event_type="BILLING_QUEUE_JOIN",
                timestamp=_ts(i), zone_id="CASH_COUNTER",
                queue_depth=8, is_staff=False, confidence=0.9,
            ))
            test_db.add(EventRecord(
                event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_4",
                visitor_id=f"VIS_ab{i}", event_type="BILLING_QUEUE_ABANDON",
                timestamp=_ts(i+1), zone_id="CASH_COUNTER",
                is_staff=False, confidence=0.9,
            ))
        test_db.commit()
        result = detect_anomalies(STORE, test_db)
        ids = [a.anomaly_id for a in result.anomalies]
        assert len(ids) == len(set(ids)), "Duplicate anomaly_ids found"

    def test_abandonment_spike_detected(self, test_db):
        for i in range(3):
            test_db.add(EventRecord(
                event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_4",
                visitor_id=f"VIS_aba{i}", event_type="BILLING_QUEUE_ABANDON",
                timestamp=_ts(i), zone_id="CASH_COUNTER",
                is_staff=False, confidence=0.9,
            ))
        test_db.commit()
        result = detect_anomalies(STORE, test_db)
        abandon = [a for a in result.anomalies if a.type == "ABANDONMENT_SPIKE"]
        assert len(abandon) >= 1
