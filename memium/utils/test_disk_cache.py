import asyncio
from pathlib import Path

import pydantic
import pytest
from sqlalchemy import text

from memium.utils import disk_cache
from memium.utils.disk_cache import DiskCache


class Input(pydantic.BaseModel):
    key: str


class Result(pydantic.BaseModel):
    value: int


def test_unreadable_entry_is_a_miss(tmp_path: Path):
    """An entry written by an older version of the cached function should be recomputed,
    rather than failing the run."""
    computations = 0

    async def compute(input_value: Input) -> Result:
        nonlocal computations
        computations += 1
        return Result(value=len(input_value.key))

    async def run() -> list[Result]:
        cache = DiskCache[Input, Result](
            cache_file=str(tmp_path / "cache.sqlite"),
            compute_fn=compute,
            cache_key_fn=lambda it: it.key,
            result_type=Result,
        )

        # An entry the result type cannot read
        await cache._set_cached("ab", Result(value=0))  # type: ignore[PrivateUsage]
        async with cache.engine.begin() as conn:
            await conn.execute(text("UPDATE cache SET value = '{\"old_shape\": true}'"))

        results = [await cache(Input(key="ab")), await cache(Input(key="ab"))]
        await cache.close()
        return results

    results = asyncio.run(run())

    assert results == [Result(value=2), Result(value=2)]
    # Recomputed once, then read back from the cache it replaced
    assert computations == 1


def test_get_many_computes_and_stores_only_misses_and_keeps_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # Reading the cached keys takes several queries
    monkeypatch.setattr(disk_cache, "KEYS_PER_QUERY", 2)
    computed: list[str] = []

    async def compute(input_value: Input) -> Result:
        computed.append(input_value.key)
        if input_value.key == "fail":
            raise ValueError
        return Result(value=int(input_value.key))

    def get_many(keys: list[str]) -> list[int]:
        async def run() -> list[Result]:
            cache = DiskCache[Input, Result](
                cache_file=str(tmp_path / "cache.sqlite"),
                compute_fn=compute,
                cache_key_fn=lambda it: it.key,
                result_type=Result,
            )
            try:
                return await cache.get_many([Input(key=it) for it in keys], max_concurrency=1)
            finally:
                await cache.close()

        return [it.value for it in asyncio.run(run())]

    assert get_many(["0", "2", "4"]) == [0, 2, 4]
    assert computed == ["0", "2", "4"]

    # Results computed before a failure are kept
    computed.clear()
    with pytest.raises(ExceptionGroup):
        get_many(["0", "2", "4", "6", "fail"])
    assert computed == ["6", "fail"]

    computed.clear()
    assert get_many(["7", "6", "5", "4", "3", "2", "1", "0", "1"]) == [7, 6, 5, 4, 3, 2, 1, 0, 1]
    assert computed == ["7", "5", "3", "1"]
