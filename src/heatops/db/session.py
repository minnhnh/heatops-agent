from dataclasses import dataclass

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


@dataclass(frozen=True, slots=True)
class Database:
    """Async database engine and session factory owned by the application."""

    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]

    async def dispose(self) -> None:
        """Release pooled database connections."""
        await self.engine.dispose()


def create_database(database_url: str, *, echo: bool = False) -> Database:
    """Create an async engine and an expire-safe session factory."""
    engine = create_async_engine(database_url, echo=echo, pool_pre_ping=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    return Database(engine=engine, sessions=sessions)
