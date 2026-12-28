import itertools
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

import anyio
from pydantic import BaseModel, ValidationError
from sqlalchemy import String, Text, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

log = logging.getLogger(__name__)

# Below SQLite's limit on variables per query, which was 999 in older versions
KEYS_PER_QUERY = 900


class Base(DeclarativeBase):
    pass


class CacheEntry(Base):
    __tablename__ = "cache"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


@dataclass
class DiskCache[T: BaseModel, S: BaseModel]:
    """
    An async disk-based cache using SQLAlchemy/SQLite for Pydantic models.

    Args:
        cache_file: Path to the SQLite database file
        compute_fn: Async function to compute the result from input
        cache_key_fn: Function to generate a cache key from input
        result_type: The Pydantic model class for the result (needed for deserialization)
    """

    cache_file: str
    compute_fn: Callable[[T], Awaitable[S]]
    cache_key_fn: Callable[[T], str]
    result_type: type[S]

    def __post_init__(self) -> None:
        # Use aiosqlite driver for async SQLite support
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.cache_file}")
        self._initialized = False

    async def _ensure_tables(self) -> None:
        """Create tables if they don't exist (lazy initialization)."""
        if not self._initialized:
            async with self.engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            self._initialized = True

    async def _get_cached(self, keys: Sequence[str]) -> dict[str, S]:
        """Retrieve the readable entries among the keys.

        Reads many keys per query, since a session and a query per key dominates the runtime when most are cached."""
        await self._ensure_tables()

        cached: dict[str, S] = {}
        async with AsyncSession(self.engine) as session:
            for batch in itertools.batched(keys, KEYS_PER_QUERY):
                stmt = select(CacheEntry.key, CacheEntry.value).where(CacheEntry.key.in_(batch))
                for key, value in (await session.execute(stmt)).tuples():
                    try:
                        cached[key] = self.result_type.model_validate_json(value)
                    except ValidationError:
                        log.warning(f"Could not read cache entry for '{key}', recomputing it")

        return cached

    async def _set_cached(self, key: str, value: S) -> None:
        """Store a value in the cache."""
        await self._ensure_tables()

        async with AsyncSession(self.engine) as session:
            entry = await session.get(CacheEntry, key)

            if entry is not None:
                entry.value = value.model_dump_json()
            else:
                entry = CacheEntry(key=key, value=value.model_dump_json())
                session.add(entry)

            await session.commit()

    async def get_many(self, input_values: Sequence[T], max_concurrency: int) -> list[S]:
        """
        Get the results for the inputs, in the same order, using cache where available.

        Args:
            input_values: The input Pydantic models
            max_concurrency: How many missing results to compute at a time

        Returns:
            The computed or cached results
        """
        keys = [self.cache_key_fn(it) for it in input_values]
        input_by_key = dict(zip(keys, input_values, strict=True))

        results = await self._get_cached(list(input_by_key))
        missing = [key for key in input_by_key if key not in results]
        log.info(f"Found {len(results)} results in the cache, computing {len(missing)}")

        semaphore = anyio.Semaphore(max_concurrency)

        async def compute(key: str) -> None:
            async with semaphore:
                result = await self.compute_fn(input_by_key[key])
                # Store each result immediately, so it is kept if another one fails.
                # Shielded, since cancelling a query leaves a thread which keeps the process from exiting.
                with anyio.CancelScope(shield=True):
                    await self._set_cached(key, result)
                results[key] = result

        async with anyio.create_task_group() as tg:
            for key in missing:
                tg.start_soon(compute, key)

        return [results[key] for key in keys]

    async def __call__(self, input_value: T) -> S:
        """Get the result for a single input, using cache if available."""
        return (await self.get_many([input_value], max_concurrency=1))[0]

    async def close(self) -> None:
        """Close the database engine and release resources."""
        await self.engine.dispose()
