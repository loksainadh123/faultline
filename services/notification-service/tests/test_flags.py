import asyncio
import os
from pathlib import Path

import pytest

from notification_service.flags import FeatureFlags


def write(path: Path, content: str) -> None:
    """Replace the file the way the fault injector does (write elsewhere, then rename), and
    move its time forward so a rewrite within the clock's resolution still counts."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(content)
    if path.exists():
        later = path.stat().st_mtime_ns + 1_000_000_000
        os.utime(tmp, ns=(later, later))
    tmp.replace(path)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "notification-service.json"


def test_without_a_file_no_flag_is_set(path: Path) -> None:
    flags = FeatureFlags(path)

    assert not flags.is_on("anything")
    assert flags.number("anything", 7) == 7


def test_reads_booleans_and_whole_numbers_at_startup(path: Path) -> None:
    write(path, '{"broken": true, "off": false, "limit_ms": 5}')

    flags = FeatureFlags(path)

    assert flags.is_on("broken")
    assert not flags.is_on("off")
    assert flags.number("limit_ms", 1000) == 5


def test_a_value_of_the_wrong_type_counts_as_unset(path: Path) -> None:
    write(path, '{"broken": "true", "limit_ms": 2.5, "other": true, "one": 1}')

    flags = FeatureFlags(path)

    assert not flags.is_on("broken")
    assert not flags.is_on("one")
    assert flags.number("limit_ms", 1000) == 1000
    assert flags.number("other", 1000) == 1000  # true is not the number 1


def test_picks_up_a_change_without_a_restart(path: Path) -> None:
    flags = FeatureFlags(path)

    write(path, '{"broken": true}')
    flags.reload()
    assert flags.is_on("broken")

    write(path, "{}")
    flags.reload()
    assert not flags.is_on("broken")


def test_a_removed_file_clears_the_flags(path: Path) -> None:
    write(path, '{"broken": true}')
    flags = FeatureFlags(path)

    path.unlink()
    flags.reload()

    assert not flags.is_on("broken")


def test_a_broken_file_keeps_the_last_good_flags(path: Path) -> None:
    write(path, '{"broken": true}')
    flags = FeatureFlags(path)

    write(path, '{"broken": tr')
    flags.reload()
    assert flags.is_on("broken")

    write(path, '["broken"]')
    flags.reload()
    assert flags.is_on("broken")


def test_a_fixed_file_is_read_again_after_a_broken_one(path: Path) -> None:
    write(path, '{"broken": true}')
    flags = FeatureFlags(path)
    write(path, "not json")
    flags.reload()

    write(path, '{"broken": false}')
    flags.reload()

    assert not flags.is_on("broken")


async def test_watch_applies_a_change_within_its_interval(path: Path) -> None:
    flags = FeatureFlags(path)
    task = asyncio.create_task(flags.watch(interval_s=0.01))
    try:
        write(path, '{"broken": true}')
        for _ in range(100):
            if flags.is_on("broken"):
                break
            await asyncio.sleep(0.01)
        assert flags.is_on("broken")
    finally:
        task.cancel()
