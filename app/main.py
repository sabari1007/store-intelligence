"""
main.py — FastAPI entrypoint for Store Intelligence API.

Endpoints:
  POST /events/ingest
  GET  /stores/{id}/metrics
  GET  /stores/{id}/funnel
  GET  /stores/{id}/heatmap
  GET  /stores/{id}/anomalies
  GET  /health

All requests are logged with trace_id, store_id, endpoint, latency_ms, status_code.
"""
import time
import uuid
import logging
import sys
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, HTMLResponse, FileResponse
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from app.database import init_db, get_db
from app.models import IngestRequest, IngestResponse
from app.ingestion import ingest_events
from app.metrics import compute_metrics, compute_funnel, compute_heatmap
from app.anomalies import detect_anomalies
from app.health import get_health

# ---- Structured logging ----
logging.basicConfig(
    level=logging.INFO,
    format='{"time":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
    stream=sys.stdout,
)
logger = logging.getLogger("store_intelligence")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    logger.info("Database initialised")
    yield
    logger.info("Shutdown")


app = FastAPI(
    title="Store Intelligence API",
    description="Purplle / Apex Retail offline store analytics",
    version="1.0.0",
    lifespan=lifespan,
)


# ---- Request logging middleware ----
@app.middleware("http")
async def log_requests(request: Request, call_next):
    trace_id = str(uuid.uuid4())[:8]
    request.state.trace_id = trace_id
    start = time.time()

    # Extract store_id from path if present
    store_id = None
    parts = request.url.path.split("/")
    if "stores" in parts:
        idx = parts.index("stores")
        if idx + 1 < len(parts):
            store_id = parts[idx + 1]

    try:
        response = await call_next(request)
        latency_ms = round((time.time() - start) * 1000, 1)
        event_count = getattr(request.state, "event_count", None)
        logger.info(
            f"trace_id={trace_id} endpoint={request.url.path} method={request.method} "
            f"store_id={store_id} status={response.status_code} latency_ms={latency_ms}"
            + (f" event_count={event_count}" if event_count else "")
        )
        return response
    except Exception as e:
        latency_ms = round((time.time() - start) * 1000, 1)
        logger.error(f"trace_id={trace_id} endpoint={request.url.path} error={str(e)[:200]}")
        return JSONResponse(
            status_code=500,
            content={"error": "Internal server error", "trace_id": trace_id}
        )


# ---- DB availability guard ----
def get_db_or_503():
    db_gen = get_db()
    try:
        db = next(db_gen)
        yield db
    except OperationalError as e:
        raise HTTPException(
            status_code=503,
            detail={"error": "Database unavailable", "detail": str(e)[:200]}
        )
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass


# ---- Endpoints ----

@app.post("/events/ingest", response_model=IngestResponse)
async def ingest(request: Request, payload: IngestRequest, db: Session = Depends(get_db_or_503)):
    request.state.event_count = len(payload.events)
    result = ingest_events(payload.events, db)
    return IngestResponse(**result)


@app.get("/stores/{store_id}/metrics")
async def metrics(store_id: str, db: Session = Depends(get_db_or_503)):
    return compute_metrics(store_id, db)


@app.get("/stores/{store_id}/funnel")
async def funnel(store_id: str, db: Session = Depends(get_db_or_503)):
    return compute_funnel(store_id, db)


@app.get("/stores/{store_id}/heatmap")
async def heatmap(store_id: str, db: Session = Depends(get_db_or_503)):
    return compute_heatmap(store_id, db)


@app.get("/stores/{store_id}/anomalies")
async def anomalies(store_id: str, db: Session = Depends(get_db_or_503)):
    return detect_anomalies(store_id, db)


@app.get("/health")
async def health(db: Session = Depends(get_db_or_503)):
    return get_health(db)


@app.get("/")
async def root():
    return {"service": "Store Intelligence API", "status": "running", "docs": "/docs", "dashboard": "/dashboard"}


@app.get("/dashboard")
async def dashboard():
    """Serve the real-time analytics dashboard"""
    dashboard_path = os.path.join(os.path.dirname(__file__), "dashboard.html")
    try:
        with open(dashboard_path, "r") as f:
            return HTMLResponse(content=f.read())
    except FileNotFoundError:
        return JSONResponse(
            status_code=404,
            content={"error": "Dashboard not found"}
        )
