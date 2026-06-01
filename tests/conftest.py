"""
conftest.py — Shared test fixtures for Store Intelligence API tests.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, EventRecord
from app.main import app, get_db_or_503


@pytest.fixture(scope="function")
def test_db():
    """In-memory SQLite for each test function."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


@pytest.fixture(scope="function")
def client(test_db):
    """TestClient with DB dependency overridden to use in-memory DB."""
    def override_db():
        yield test_db

    app.dependency_overrides[get_db_or_503] = override_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def sample_entry_event():
    return {
        "event_id": "test-entry-001",
        "store_id": "STORE_BLR_002",
        "camera_id": "CAM_3",
        "visitor_id": "VIS_aaa001",
        "event_type": "ENTRY",
        "timestamp": "2026-04-10T10:00:00Z",
        "zone_id": None,
        "dwell_ms": 0,
        "is_staff": False,
        "confidence": 0.92,
        "metadata": {"queue_depth": None, "sku_zone": None, "session_seq": 0}
    }


@pytest.fixture
def sample_billing_event():
    return {
        "event_id": "test-billing-001",
        "store_id": "STORE_BLR_002",
        "camera_id": "CAM_4",
        "visitor_id": "VIS_aaa001",
        "event_type": "ZONE_ENTER",
        "timestamp": "2026-04-10T10:05:00Z",
        "zone_id": "CASH_COUNTER",
        "dwell_ms": 0,
        "is_staff": False,
        "confidence": 0.88,
        "metadata": {"queue_depth": None, "sku_zone": "CASH_COUNTER", "session_seq": 3}
    }
