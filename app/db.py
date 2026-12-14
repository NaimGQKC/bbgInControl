from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


FROZEN_NOW: datetime | None = None  # tests can freeze/advance the clock


def utcnow() -> datetime:
    """All datetimes in the DB are naive UTC."""
    if FROZEN_NOW is not None:
        return FROZEN_NOW
    return datetime.now(timezone.utc).replace(tzinfo=None)


_engine = None
_Session = None


def _url(url: str) -> str:
    # Supabase / Railway give "postgres://" or "postgresql://"; use the psycopg 3 driver.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def get_engine():
    global _engine, _Session
    if _engine is None:
        url = _url(get_settings().database_url)
        kwargs = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
        _engine = create_engine(url, **kwargs)
        _Session = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def reset_engine():
    """Used by tests to point at a fresh database."""
    global _engine, _Session
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _Session = None


def is_postgres() -> bool:
    return get_engine().dialect.name == "postgresql"


def init_db():
    from . import models  # noqa: F401  (register tables)

    Base.metadata.create_all(get_engine())
    ensure_indexes()


# create_all never alters an existing table, so indexes added later are created here (idempotent, Postgres and SQLite). The first ones come from
# production stats (14 Dec): webhook_events had 2.7M sequential scans (the watchdog and the sweeper filter on processed_at / received_at every few minutes).
INDEXES = [
    ("ix_webhook_events_received_at", "webhook_events", "received_at"),
    ("ix_webhook_events_processed_received", "webhook_events", "processed_at, received_at"),
    ("ix_jobs_status_run_at", "jobs", "status, run_at"),
    ("ix_events_name_at", "events", "name, at"),
    ("ix_events_account_name", "events", "account_id, name"),
]


def ensure_indexes() -> None:
    from sqlalchemy import text

    eng = get_engine()
    for name, table, cols in INDEXES:
        try:
            with eng.begin() as c:
                c.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({cols})"))
        except Exception:  # an index is an optimisation: never stop the app from starting
            import logging

            logging.getLogger("sparrow.db").warning("could not create index %s", name, exc_info=True)


@contextmanager
def session_scope():
    get_engine()
    s = _Session()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
