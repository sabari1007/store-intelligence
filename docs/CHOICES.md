# CHOICES.md — Engineering Decisions

## Decision 1 — Detection Model: YOLOv8n

### Options considered

| Option | Pros | Cons |
|--------|------|------|
| YOLOv8n | Fast, accurate on persons, pip-installable, well-documented | Needs GPU for real-time; CPU batch is ~2fps on 1080p |
| RT-DETR | State-of-art accuracy | Larger, slower, less tooling |
| MediaPipe Pose | Lightweight, CPU-friendly | Not designed for multi-person counting; skeleton not needed |
| OpenCV HOG | No extra deps | Low accuracy, misses occluded persons, high false positive rate |
| GPT-4V / Claude Vision | Could handle staff detection, zone classification, group counting in one call | $$$, 1-2s/frame latency, rate limits make video processing impractical |

### What AI suggested
I asked Claude: "For a retail CCTV pipeline that needs to count persons, track movement, and classify staff, which detection model gives the best accuracy-vs-speed tradeoff for batch processing 20-minute 1080p clips at 15fps?"

Claude suggested YOLOv8s (the small variant) for better accuracy, noting that n (nano) might struggle with occlusion. It also mentioned ByteTrack as the standard tracker pairing.

### What I chose and why
**YOLOv8n** for the detection model, with a **custom IoU+centroid tracker** instead of ByteTrack.

- YOLOv8n over YOLOv8s: the nano variant is fast enough for batch processing, and accuracy on person class at 1080p is sufficient for counting. We're not doing fine-grained pose estimation.
- Custom tracker over ByteTrack: ByteTrack requires a separate install (supervision integration), and for a retail environment with low person density (5–20 people in frame at once), simple IoU matching is reliable. ByteTrack's kalman filter becomes relevant at higher densities or faster movement — not the case here.
- No VLM for per-frame analysis: the latency and cost are prohibitive for video. I use heuristics for staff detection and zone classification, and note in DESIGN.md where a VLM would improve accuracy.

**Edge case handling with this choice:**
- Groups entering simultaneously: YOLOv8 detects individual bounding boxes even in groups. The tracker assigns separate `visitor_id` values per bounding box. Group entry of 3 people → 3 ENTRY events.
- Partial occlusion: confidence score drops on occluded detections. We emit the event with its real confidence score — never suppress, never falsely elevate.
- Empty periods: no detections → no events. The API handles zero-count correctly (no crash, returns `unique_visitors: 0`).

---

## Decision 2 — Event Schema Design

### Options considered

**Option A (chosen):** Flat schema with `metadata` for optional fields. One event per action.

**Option B:** Hierarchical schema with nested `session` object wrapping all events. Easier for session-level queries but harder to stream and harder to ingest incrementally.

**Option C:** Separate schemas for different event types (EntryEvent, DwellEvent, etc.). Type-safe but verbose; 8 classes for 8 event types creates friction in the ingest pipeline.

### What AI suggested
Claude recommended Option B for easier session-level analytics, noting that the funnel computation would be simpler if events were pre-grouped by session.

### What I chose and why
**Option A** — flat schema with `metadata` for sparse fields.

I disagreed with Claude on this. The challenge spec defines a specific flat schema, and there's a strong engineering reason for it: flat events are easier to stream, easier to store in a relational table, easier to index, and the session grouping can always be done at query time using `DISTINCT visitor_id`. A hierarchical schema makes ingest harder and streaming impossible (you'd have to buffer all events for a session before emitting).

The `metadata` object holds fields that are only relevant for specific event types (`queue_depth` for `BILLING_QUEUE_JOIN`, `sku_zone` for zone events). Null fields in metadata are expected and not errors.

**`session_seq`**: I kept this as an ordinal counter per visitor per session, incremented at event emission. It's useful for debugging (was this the 3rd or 13th event in this session?) but not used in any metric computation.

---

## Decision 3 — API Architecture: SQLite vs PostgreSQL + session deduplication

### Options considered

**Option A (chosen):** SQLite with SQLAlchemy ORM. DB file in `/data/store_intelligence.db`.

**Option B:** PostgreSQL via Docker Compose service. Better concurrency, full ACID, production-grade.

**Option C:** In-memory dict + periodic persistence. Fastest reads, but no durability and complex to implement correctly.

### What AI suggested
Claude strongly recommended PostgreSQL for a "production-aware" system. It pointed out that SQLite's write serialisation would bottleneck a multi-store live ingest scenario.

### What I chose and why
**SQLite** for this submission, with a **documented path to PostgreSQL**.

Here's my reasoning: the challenge asks for `docker compose up` with no manual steps. Adding a PostgreSQL service adds complexity (init scripts, health checks, connection retry logic), and for a single-store 20-minute clip, SQLite is orders of magnitude more than sufficient. The connection string is in an environment variable (`DB_PATH`), so swapping to PostgreSQL is a one-line change in `database.py`. The SQLAlchemy ORM abstracts over the difference entirely.

Where I agree with Claude: at 40 live stores sending events in real time, SQLite would become a bottleneck at the write path (single writer lock). The migration path is: change `create_engine` URL → PostgreSQL, add connection pool settings (`pool_size`, `max_overflow`), add `asyncpg` for async I/O, partition the events table by `store_id + date`. None of these are architectural changes — they're configuration changes.

**Idempotency implementation:**
`event_id` is the SQLite primary key. A second `INSERT` with the same `event_id` triggers `IntegrityError`, which we catch and treat as success (the event was already processed). This is simpler and more correct than an `INSERT OR IGNORE` because it lets us log the duplicate for observability without failing the batch.
