# DESIGN.md — Store Intelligence API

## System Overview

This system processes raw CCTV footage from a Purplle beauty retail store (Brigade Road, Bangalore) and produces real-time store analytics via a REST API. The pipeline runs in four stages:

```
CCTV Clips (MP4)
    │
    ▼
Detection Layer (YOLOv8n + Custom Tracker)
    │ structured JSONL events
    ▼
Intelligence API (FastAPI + SQLite)
    │
    ▼
/metrics  /funnel  /heatmap  /anomalies  /health
```

---

## Stage 1 — Detection Layer

**`pipeline/detect.py`** processes each clip frame-by-frame (every 5th frame at 15fps = 3fps effective). For each frame:

1. YOLOv8n detects all persons (class 0) with confidence > 0.25
2. Custom `StoreTracker` links detections to existing tracks using IoU + centroid distance
3. Tracks that disappear for >1.5s are marked as exits; their last position is stored in a re-entry gallery
4. New detections near the entry edge that match a gallery entry (within 90s, correct side) → `REENTRY` event; otherwise → `ENTRY`
5. Zone assignment uses horizontal position of the centroid, mapped to brand zones per camera (see `CAMERA_ZONE_MAP` in `detect.py`)
6. Staff detection: heuristic based on torso region colour (purple/magenta = Purplle uniform)

**Zone geometry** was derived directly from the store layout floor plan (`data/store_layout_image.png`), which shows the exact positions of brand walls, the Nail Unit/Fragrance island, the Cash Counter, and the entry door.

**Known limitations:**
- Zone assignment is 1D (horizontal position only). A 2D polygon approach would be more precise but requires known camera calibration.
- Staff detection is heuristic-only. A small labelled dataset would enable a proper classifier.
- Cross-camera deduplication (CAM_3 and CAM_2 overlap) is not implemented; events from the same person on different cameras get different `visitor_id` values. The API uses `event_type=ENTRY` as the canonical session starter (only emitted from CAM_3), which limits double-counting in visitor counts.

---

## Stage 2 — Event Schema

Events follow the required schema exactly. Key design choices:
- `event_id`: UUID v4, generated at emission time — globally unique
- `visitor_id`: `VIS_` + 6-char hex — stable within a session, reused on re-entry
- `timestamp`: derived from `clip_start_dt + frame_idx/fps` — anchored to real wall-clock time using the clip's known start time
- `confidence`: never suppressed — low-confidence events are emitted with their raw score

---

## Stage 3 — Intelligence API

**FastAPI** with **SQLAlchemy + SQLite**. SQLite was chosen for simplicity (no external service needed, sufficient for single-store throughput). PostgreSQL would be a drop-in swap for production.

### Conversion rate computation

```
conversion_rate = |visitors who entered CASH_COUNTER AND a POS transaction 
                  occurred within 5 minutes of their billing entry| 
                  / unique customer visitors
```

POS data comes from the Brigade Bangalore CSV (`data/pos_transactions.csv`). There is no customer_id in POS — correlation is done by matching a visitor's `ZONE_ENTER(CASH_COUNTER)` timestamp to any transaction within a 5-minute window.

### Deduplication

`/events/ingest` is idempotent by `event_id` (SQLite primary key). Duplicate POST payloads are silently absorbed — no error, accepted count incremented.

### Session-based funnel

The funnel uses `DISTINCT visitor_id` at each stage, not raw event counts. A visitor who re-enters is not double-counted because ENTRY events use the same `visitor_id` for re-entry (REENTRY event type).

---

## Stage 4 — Production Readiness

- **Structured logging**: Every request logs `trace_id`, `endpoint`, `store_id`, `latency_ms`, `status_code`, `event_count`
- **Graceful degradation**: DB unavailable → HTTP 503 with structured body, no stack traces
- **Idempotency**: verified by test `test_idempotent_duplicate_event_id`
- **Docker**: `docker compose up` — single command, no manual steps

---

## AI-Assisted Decisions

**1. Zone assignment strategy**
I asked Claude to evaluate three approaches: (a) 1D horizontal binning, (b) polygon-based zones with camera homography, (c) VLM zone classification per frame. Claude suggested (b) as most accurate. I chose (a) because we don't have camera calibration data, and the store layout shows a linear shelf arrangement where horizontal position is a reasonable proxy. I noted this limitation in the code.

**2. Staff detection**
Claude suggested training a binary classifier on torso crops. I agreed in principle but chose the colour heuristic for the MVP because: (a) no labelled training data, (b) Purplle staff wear a distinctive purple uniform visible in the store layout photos, (c) the heuristic can be replaced with a proper model once labelled clips are available.

**3. Re-entry gallery TTL**
I asked Claude: "what TTL should I use for re-entry matching?" Claude suggested 60 seconds, reasoning that most re-entries happen quickly (stepped out to take a call, etc.). I increased this to 90 seconds based on the challenge description mentioning re-entry as a known vendor problem — a tighter TTL would miss deliberate re-entries. This is exposed as a configurable parameter in `StoreTracker`.
