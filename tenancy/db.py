from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from tenancy.errors import ApiError
from tenancy.models import Base

_engine: AsyncEngine | None = None
_sessions: async_sessionmaker[AsyncSession] | None = None
_jwt_secret = ""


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


def configure(database_url: str, jwt_secret: str) -> None:
    """Turn tenancy on when both settings are present; refuse a half-configured setup."""
    global _engine, _sessions, _jwt_secret
    if not database_url and not jwt_secret:
        _engine = _sessions = None
        _jwt_secret = ""
        return
    if not database_url or not jwt_secret:
        raise RuntimeError("Set both DATABASE_URL and IDENTITY_JWT_SECRET to enable multi-tenancy, or neither")
    if len(jwt_secret) < 32:
        raise RuntimeError("IDENTITY_JWT_SECRET must be at least 32 characters")

    engine = create_async_engine(_async_url(database_url), pool_pre_ping=True)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")
    _engine = engine
    _sessions = async_sessionmaker(engine, expire_on_commit=False)
    _jwt_secret = jwt_secret


def enabled() -> bool:
    return _engine is not None


def jwt_secret() -> str:
    return _jwt_secret


def session() -> AsyncSession:
    if _sessions is None:
        raise ApiError(503, "Multi-tenancy is not configured")
    return _sessions()


async def create_tables() -> None:
    if _engine is None:
        return
    async with _engine.begin() as connection:
        if _engine.dialect.name == "postgresql":
            # Several workers may start at once; let one create the tables.
            await connection.execute(text("SELECT pg_advisory_xact_lock(727274)"))
        await connection.run_sync(Base.metadata.create_all)


async def dispose() -> None:
    if _engine is not None:
        await _engine.dispose()
