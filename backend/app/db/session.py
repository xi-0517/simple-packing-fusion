from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from app.core.config import settings


class Base(DeclarativeBase):
    pass


engine = None
SessionLocal = None


def _keep_sqlite_temp_in_memory(target) -> None:
    """Never let an ORDER BY depend on the temp directory.

    SQLite spills sorts and hash tables to a temp file once a query gets past a
    handful of rows.  When the system temp directory is unwritable -- which does
    happen on locked-down Windows profiles -- an ordinary
    ``/loading/plans`` listing fails with "unable to open database file", which
    reads like a corrupt database and is not one.  These tables are small, so
    the safe answer is to keep those structures in memory.
    """
    @event.listens_for(target, "connect")
    def _pragmas(dbapi_connection, _record):  # pragma: no cover - driver hook
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA temp_store = MEMORY")
        finally:
            cursor.close()


def configure_engine(database_url: str | None = None):
    """(Re)bind the SQLAlchemy engine. Tests use this to isolate SQLite files."""
    global engine, SessionLocal
    url = database_url or settings.database_url
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=connect_args, future=True)
    if url.startswith("sqlite"):
        _keep_sqlite_temp_in_memory(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    return engine


configure_engine()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
