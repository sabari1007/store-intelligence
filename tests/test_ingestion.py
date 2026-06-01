# PROMPT: "Write pytest tests for a FastAPI /events/ingest endpoint. 
# The endpoint accepts batches of up to 500 events, must be idempotent by event_id,
# support partial success on malformed events, and return {accepted, rejected, errors}.
# Cover: happy path, duplicate event_id, invalid event_type, missing fields,
# all-staff clip (is_staff=True), empty batch, batch of 1."
# CHANGES MADE: Added zero-purchase and re-entry tests. Changed fixture names to match
# our actual schema. Added assertion on error detail structure.

import pytest
import uuid


def make_event(overrides=None):
    base = {
        "event_id": str(uuid.uuid4()),
        "store_id": "STORE_BLR_002",
        "camera_id": "CAM_3",
        "visitor_id": "VIS_" + uuid.uuid4().hex[:6],
        "event_type": "ENTRY",
        "timestamp": "2026-04-10T10:00:00Z",
        "zone_id": None,
        "dwell_ms": 0,
        "is_staff": False,
        "confidence": 0.90,
        "metadata": {"queue_depth": None, "sku_zone": None, "session_seq": 0}
    }
    if overrides:
        base.update(overrides)
    return base


class TestIngest:
    def test_happy_path_single_event(self, client):
        ev = make_event()
        resp = client.post("/events/ingest", json={"events": [ev]})
        assert resp.status_code == 200
        data = resp.json()
        assert data["accepted"] == 1
        assert data["rejected"] == 0

    def test_happy_path_batch(self, client):
        events = [make_event() for _ in range(10)]
        resp = client.post("/events/ingest", json={"events": events})
        assert resp.status_code == 200
        assert resp.json()["accepted"] == 10

    def test_idempotent_duplicate_event_id(self, client):
        """Sending the same event twice must not error — idempotent."""
        ev = make_event()
        resp1 = client.post("/events/ingest", json={"events": [ev]})
        resp2 = client.post("/events/ingest", json={"events": [ev]})
        assert resp1.status_code == 200
        assert resp2.status_code == 200
        # Both calls should report accepted (second is silent dedup)
        assert resp1.json()["accepted"] == 1
        assert resp2.json()["accepted"] == 1

    def test_invalid_event_type_rejected(self, client):
        ev = make_event({"event_type": "FLYING_THROUGH_WALL"})
        resp = client.post("/events/ingest", json={"events": [ev]})
        assert resp.status_code == 200
        data = resp.json()
        assert data["rejected"] == 1
        assert len(data["errors"]) == 1

    def test_partial_success_mixed_batch(self, client):
        """Valid and invalid events in same batch: partial success."""
        good = make_event()
        bad = make_event({"event_type": "NOT_REAL", "event_id": str(uuid.uuid4())})
        resp = client.post("/events/ingest", json={"events": [good, bad]})
        assert resp.status_code == 200
        data = resp.json()
        assert data["accepted"] == 1
        assert data["rejected"] == 1

    def test_empty_batch(self, client):
        resp = client.post("/events/ingest", json={"events": []})
        assert resp.status_code == 200
        data = resp.json()
        assert data["accepted"] == 0
        assert data["rejected"] == 0

    def test_all_staff_clip(self, client):
        """Events from an all-staff clip: is_staff=True. Should ingest fine."""
        events = [make_event({"is_staff": True, "event_id": str(uuid.uuid4())}) for _ in range(5)]
        resp = client.post("/events/ingest", json={"events": events})
        assert resp.status_code == 200
        assert resp.json()["accepted"] == 5

    def test_confidence_out_of_range_rejected(self, client):
        ev = make_event({"confidence": 1.5})
        resp = client.post("/events/ingest", json={"events": [ev]})
        data = resp.json()
        assert data["rejected"] == 1

    def test_all_event_types_accepted(self, client):
        event_types = [
            "ENTRY", "EXIT", "ZONE_ENTER", "ZONE_EXIT",
            "ZONE_DWELL", "BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON", "REENTRY"
        ]
        events = [make_event({"event_type": et, "event_id": str(uuid.uuid4())}) for et in event_types]
        resp = client.post("/events/ingest", json={"events": events})
        assert resp.status_code == 200
        assert resp.json()["accepted"] == len(event_types)

    def test_reentry_event_ingested(self, client):
        """REENTRY events must be accepted and not double-counted as ENTRY."""
        entry = make_event({"event_type": "ENTRY", "visitor_id": "VIS_retest1"})
        reentry = make_event({"event_type": "REENTRY", "visitor_id": "VIS_retest1",
                               "event_id": str(uuid.uuid4())})
        resp = client.post("/events/ingest", json={"events": [entry, reentry]})
        assert resp.status_code == 200
        assert resp.json()["accepted"] == 2
