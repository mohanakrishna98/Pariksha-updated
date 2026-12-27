import re

from sqlalchemy import event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from tenancy.errors import ApiError
from tenancy.models import Base, Release

_engine: AsyncEngine | None = None
_sessions: async_sessionmaker[AsyncSession] | None = None
_app_id = _base_url = ""


def _async_url(database_url: str):
    """Accept the plain postgres:// URLs hosting providers hand out."""
    url = make_url(database_url)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+asyncpg")
        query = dict(url.query)
        query.pop("channel_binding", None)
        if "sslmode" in query:  # libpq's name; asyncpg calls it ssl
            query["ssl"] = query.pop("sslmode")
        url = url.set(query=query)
    elif url.drivername == "sqlite":
        url = url.set(drivername="sqlite+aiosqlite")
    return url


def configure(database_url: str, app_id: str, base_url: str = "https://www.buildai.space") -> None:
    """Turn tenancy on when both settings are present; refuse a half-configured setup."""
    global _engine, _sessions, _app_id, _base_url
    if not database_url and not app_id:
        _engine = _sessions = None
        _app_id = _base_url = ""
        return
    if not database_url or not app_id:
        raise RuntimeError("Set both DATABASE_URL and BUILDAI_APP_ID to enable multi-tenancy, or neither")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", app_id) or not base_url.startswith("https://"):
        raise RuntimeError("BUILDAI_APP_ID or BUILDAI_BASE_URL is not valid")

    engine = create_async_engine(_async_url(database_url), pool_pre_ping=True)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")
    _engine = engine
    _sessions = async_sessionmaker(engine, expire_on_commit=False)
    _app_id, _base_url = app_id, base_url


def enabled() -> bool:
    return _engine is not None


def buildai_app() -> tuple[str, str]:
    return _app_id, _base_url


def session() -> AsyncSession:
    if _sessions is None:
        raise ApiError(503, "Multi-tenancy is not configured")
    return _sessions()


def _upgrade(connection) -> None:
    """Bring a database made by the first release up to date; create_all only adds new tables."""
    inspector = inspect(connection)
    if not inspector.has_table("releases"):
        return
    if "details" not in {column["name"] for column in inspector.get_columns("releases")}:
        connection.execute(text("ALTER TABLE releases ADD COLUMN details JSON"))
    for index in Release.__table__.indexes:
        index.create(connection, checkfirst=True)


async def create_tables() -> None:
    if _engine is None:
        return
    async with _engine.begin() as connection:
        if _engine.dialect.name == "postgresql":
            # Several workers may start at once; let one create the tables.
            await connection.execute(text("SELECT pg_advisory_xact_lock(727274)"))
        await connection.run_sync(_upgrade)
        await connection.run_sync(Base.metadata.create_all)


async def dispose() -> None:
    if _engine is not None:
        await _engine.dispose()
