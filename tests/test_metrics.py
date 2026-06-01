# PROMPT: "Write pytest tests for store metrics endpoints: /stores/{id}/metrics,
# /stores/{id}/funnel, /stores/{id}/heatmap. Test: empty store (zero visitors),
# funnel drop-off logic (entry > zone > billing > purchase), conversion rate,
# heatmap normalisation 0-100, data_confidence flag for < 20 sessions.
# Use an in-memory SQLite DB seeded with realistic event sequences."
# CHANGES MADE: Added zero-purchase store test. Adjusted funnel stage names to match
# our implementation. Removed POS correlation test (mocked via ENV var pointing to fixture CSV).

import pytest
import uuid
from datetime import datetime, timezone, timedelta
from sqlalchemy.orm import Session
from app.database import EventRecord
from app.metrics import compute_metrics, compute_funnel, compute_heatmap


STORE = "STORE_BLR_002"


def _ts(minutes_offset: int = 0) -> str:
    base = datetime(2026, 4, 10, 10, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(minutes=minutes_offset)).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed_visitor(db: Session, visitor_id: str, zones: list, is_staff: bool = False, start_min: int = 0):
    """Seed a full visitor session: ENTRY → ZONE_ENTER(s) → EXIT."""
    events = [
        EventRecord(event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_3",
                    visitor_id=visitor_id, event_type="ENTRY", timestamp=_ts(start_min),
                    is_staff=is_staff, confidence=0.9),
    ]
    for i, zone in enumerate(zones):
        events.append(EventRecord(
            event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_2",
            visitor_id=visitor_id, event_type="ZONE_ENTER", timestamp=_ts(start_min + i + 1),
            zone_id=zone, is_staff=is_staff, dwell_ms=60000, confidence=0.9,
        ))
        events.append(EventRecord(
            event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_2",
            visitor_id=visitor_id, event_type="ZONE_EXIT", timestamp=_ts(start_min + i + 2),
            zone_id=zone, is_staff=is_staff, dwell_ms=60000, confidence=0.9,
        ))
    events.append(EventRecord(
        event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_3",
        visitor_id=visitor_id, event_type="EXIT", timestamp=_ts(start_min + len(zones) + 2),
        is_staff=is_staff, confidence=0.9,
    ))
    for ev in events:
        db.add(ev)
    db.commit()


class TestMetrics:
    def test_empty_store_returns_zeros(self, test_db):
        m = compute_metrics(STORE, test_db)
        assert m.unique_visitors == 0
        assert m.conversion_rate == 0.0
        assert m.queue_depth == 0
        assert m.abandonment_rate == 0.0

    def test_unique_visitors_counts_customers_not_staff(self, test_db):
        seed_visitor(test_db, "VIS_cust1", ["MINIMALIST"])
        seed_visitor(test_db, "VIS_cust2", ["GOOD_VIBES"])
        seed_visitor(test_db, "VIS_staff1", ["FOH"], is_staff=True)
        m = compute_metrics(STORE, test_db)
        assert m.unique_visitors == 2  # Staff excluded

    def test_zone_dwell_computed(self, test_db):
        seed_visitor(test_db, "VIS_dwell1", ["MINIMALIST", "CASH_COUNTER"])
        m = compute_metrics(STORE, test_db)
        zone_ids = [z.zone_id for z in m.avg_dwell_per_zone]
        assert "MINIMALIST" in zone_ids or "CASH_COUNTER" in zone_ids

    def test_zero_purchase_store_no_crash(self, test_db, monkeypatch):
        """Store with visitors but no purchases: conversion_rate = 0, no crash."""
        seed_visitor(test_db, "VIS_x1", ["GOOD_VIBES"])
        seed_visitor(test_db, "VIS_x2", ["DERMDOC"])
        # Point POS CSV to non-existent file
        monkeypatch.setenv("POS_CSV", "/tmp/no_such_file.csv")
        import app.metrics as metrics_module
        metrics_module._pos_df = None  # reset cache
        m = compute_metrics(STORE, test_db)
        assert m.conversion_rate == 0.0
        assert m.unique_visitors == 2


class TestFunnel:
    def test_funnel_stages_ordered(self, test_db):
        seed_visitor(test_db, "VIS_f1", ["MINIMALIST", "CASH_COUNTER"])
        seed_visitor(test_db, "VIS_f2", ["GOOD_VIBES"])  # doesn't reach billing
        f = compute_funnel(STORE, test_db)
        stages = {s.stage: s.count for s in f.funnel}
        assert stages["Entry"] >= stages["Billing Queue"]

    def test_funnel_no_double_count_reentry(self, test_db):
        """A visitor who re-enters should not inflate the entry count."""
        vid = "VIS_reenter1"
        seed_visitor(test_db, vid, ["MINIMALIST"], start_min=0)
        # Re-entry event
        test_db.add(EventRecord(
            event_id=str(uuid.uuid4()), store_id=STORE, camera_id="CAM_3",
            visitor_id=vid, event_type="REENTRY", timestamp=_ts(30),
            is_staff=False, confidence=0.85,
        ))
        test_db.commit()
        f = compute_funnel(STORE, test_db)
        entry_stage = next(s for s in f.funnel if s.stage == "Entry")
        # Should count 1 unique visitor, not 2
        assert entry_stage.count == 1

    def test_funnel_drop_off_pct_non_negative(self, test_db):
        seed_visitor(test_db, "VIS_g1", ["FACES_CANADA", "CASH_COUNTER"])
        seed_visitor(test_db, "VIS_g2", ["LAKME"])
        f = compute_funnel(STORE, test_db)
        for stage in f.funnel:
            assert stage.drop_off_pct >= 0.0


class TestHeatmap:
    def test_heatmap_scores_0_to_100(self, test_db):
        for i in range(5):
            seed_visitor(test_db, f"VIS_heat{i}", ["MINIMALIST", "GOOD_VIBES"])
        h = compute_heatmap(STORE, test_db)
        for zone in h.zones:
            assert 0 <= zone.normalised_score <= 100

    def test_data_confidence_false_below_20_sessions(self, test_db):
        for i in range(5):
            seed_visitor(test_db, f"VIS_low{i}", ["DERMDOC"])
        h = compute_heatmap(STORE, test_db)
        assert h.data_confidence is False

    def test_data_confidence_true_above_20_sessions(self, test_db):
        for i in range(25):
            seed_visitor(test_db, f"VIS_hi{i}", ["MINIMALIST"])
        h = compute_heatmap(STORE, test_db)
        assert h.data_confidence is True

    def test_empty_store_heatmap(self, test_db):
        h = compute_heatmap(STORE, test_db)
        assert h.zones == []
        assert h.data_confidence is False
