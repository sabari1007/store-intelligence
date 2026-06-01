"""
database.py — SQLite via SQLAlchemy for event storage.
"""
from sqlalchemy import create_engine, Column, String, Integer, Float, Boolean, Index
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import StaticPool
import os

DB_PATH = os.environ.get("DB_PATH", "data/store_intelligence.db")
os.makedirs(os.path.dirname(DB_PATH) if os.path.dirname(DB_PATH) else ".", exist_ok=True)

engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class EventRecord(Base):
    __tablename__ = "events"

    event_id    = Column(String, primary_key=True)
    store_id    = Column(String, nullable=False, index=True)
    camera_id   = Column(String, nullable=False)
    visitor_id  = Column(String, nullable=False, index=True)
    event_type  = Column(String, nullable=False, index=True)
    timestamp   = Column(String, nullable=False, index=True)
    zone_id     = Column(String, nullable=True)
    dwell_ms    = Column(Integer, default=0)
    is_staff    = Column(Boolean, default=False)
    confidence  = Column(Float, default=1.0)
    queue_depth = Column(Integer, nullable=True)
    sku_zone    = Column(String, nullable=True)
    session_seq = Column(Integer, default=0)

    __table_args__ = (
        Index("ix_events_store_type", "store_id", "event_type"),
        Index("ix_events_store_ts", "store_id", "timestamp"),
        Index("ix_events_visitor", "visitor_id", "store_id"),
    )


def init_db():
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
