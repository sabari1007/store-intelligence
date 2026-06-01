# Store Intelligence API

**Offline store analytics for Purplle / Apex Retail — Brigade Road, Bangalore**

Converts raw CCTV footage into live store metrics: conversion rate, zone heatmaps, visitor funnel, and operational anomalies.

---

## Quick Start (5 commands)

```bash
git clone <repo-url> store-intelligence && cd store-intelligence
cp /path/to/your/clips/*.mp4 clips/
cp /path/to/pos_transactions.csv data/pos_transactions.csv
docker compose up --build
# API is live at http://localhost:8000
```

Then run the detection pipeline against the clips:

```bash
bash pipeline/run.sh ./clips
```

This processes all 5 clips, writes events to `data/events.jsonl`, and ingests them into the API.

---

## Manual Setup (no Docker)

```bash
pip install -r requirements.txt
mkdir -p data clips
# Copy POS CSV and video clips
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

---

## Run Detection Pipeline

```bash
# Single clip
python pipeline/detect.py \
  --clip "clips/CAM 3.mp4" \
  --camera CAM_3 \
  --clip-start "2026-04-10T10:00:00Z" \
  --out data/events.jsonl

# All clips
bash pipeline/run.sh ./clips

# Ingest into running API
python pipeline/ingest_to_api.py --events data/events.jsonl --api-url http://localhost:8000
```

---

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/events/ingest` | Ingest up to 500 events (idempotent by event_id) |
| GET | `/stores/STORE_BLR_002/metrics` | Visitors, conversion rate, dwell, queue |
| GET | `/stores/STORE_BLR_002/funnel` | Entry → Zone → Billing → Purchase funnel |
| GET | `/stores/STORE_BLR_002/heatmap` | Zone visit frequency + dwell, normalised 0–100 |
| GET | `/stores/STORE_BLR_002/anomalies` | Active anomalies with severity and suggested action |
| GET | `/health` | Service status, per-store last event, STALE_FEED detection |

Interactive docs: http://localhost:8000/docs

---

## Run Tests

```bash
pytest tests/ -v
```

---

## Project Structure

```
store-intelligence/
├── pipeline/
│   ├── detect.py          # YOLOv8n detection + custom tracker
│   ├── tracker.py         # IoU+centroid tracking, re-entry gallery
│   ├── emit.py            # Event schema + JSONL writer
│   ├── ingest_to_api.py   # Batch ingest to API
│   └── run.sh             # Process all clips end-to-end
├── app/
│   ├── main.py            # FastAPI app, middleware, all endpoints
│   ├── models.py          # Pydantic schemas
│   ├── database.py        # SQLAlchemy + SQLite setup
│   ├── ingestion.py       # Validate, dedup, store events
│   ├── metrics.py         # Real-time metrics + POS correlation
│   ├── anomalies.py       # Anomaly detection
│   └── health.py          # Health endpoint
├── tests/
│   ├── conftest.py
│   ├── test_ingestion.py
│   ├── test_metrics.py
│   └── test_anomalies.py
├── docs/
│   ├── DESIGN.md
│   └── CHOICES.md
├── data/
│   ├── store_layout.json
│   ├── pos_transactions.csv
│   └── store_layout_image.png
├── docker-compose.yml
├── Dockerfile
└── requirements.txt
```

---

## North Star Metric

**Offline Conversion Rate** = unique visitors who purchased ÷ total unique visitors

Computed by correlating `ZONE_ENTER(CASH_COUNTER)` events with POS transactions within a 5-minute window (no customer_id — time+store correlation as specified in the challenge).
