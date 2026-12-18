"""Cross-process file transactions: the shared lock and the stores that use it."""

from __future__ import annotations

import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pubmed_search.application.pipeline.store import PipelineStore
from pubmed_search.domain.entities.pipeline import ScheduleEntry
from pubmed_search.shared.locking import InterprocessLock


def _increment(root: str, times: int) -> None:
    counter = Path(root) / "counter.txt"
    for _ in range(times):
        with InterprocessLock(Path(root) / ".counter.lock"):
            value = int(counter.read_text(encoding="utf-8"))
            time.sleep(0.001)  # widen the read-modify-write window
            counter.write_text(str(value + 1), encoding="utf-8")


def test_processes_never_lose_an_update_under_the_lock(tmp_path: Path) -> None:
    (tmp_path / "counter.txt").write_text("0", encoding="utf-8")
    with ProcessPoolExecutor(max_workers=3) as pool:
        for future in [pool.submit(_increment, str(tmp_path), 20) for _ in range(3)]:
            future.result(timeout=60)
    assert (tmp_path / "counter.txt").read_text(encoding="utf-8") == "60"


def test_the_lock_is_reentrant_in_one_thread_and_released_by_the_outermost_exit(tmp_path: Path) -> None:
    lock = InterprocessLock(tmp_path / ".lock", timeout=0.2)
    with lock, InterprocessLock(tmp_path / ".lock"):
        pass
    with lock:  # released: re-acquirable
        pass


def test_a_held_lock_times_out_in_another_thread(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    def contend() -> None:
        with InterprocessLock(tmp_path / ".lock", timeout=0.05):
            pass

    with InterprocessLock(tmp_path / ".lock"), ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(TimeoutError, match="Timed out waiting for lock"):
            pool.submit(contend).result(timeout=5)


def _save_schedules(root: str, prefix: str) -> None:
    store = PipelineStore(global_data_dir=root)
    for index in range(8):
        store.save_schedule(
            ScheduleEntry(
                pipeline_name=f"{prefix}-{index}",
                cron="0 6 * * *",
                next_run=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )
        )


def test_pipeline_schedules_written_from_several_processes_are_all_kept(tmp_path: Path) -> None:
    with ProcessPoolExecutor(max_workers=2) as pool:
        for future in [pool.submit(_save_schedules, str(tmp_path), prefix) for prefix in ("left", "right")]:
            future.result(timeout=60)
    names = {entry.pipeline_name for entry in PipelineStore(global_data_dir=tmp_path).list_schedules()}
    assert names == {f"{prefix}-{index}" for prefix in ("left", "right") for index in range(8)}
