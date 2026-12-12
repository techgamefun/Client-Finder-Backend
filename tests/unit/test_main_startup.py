import asyncio
import threading

from app import main


def test_analytics_index_backfill_does_not_block_event_loop(monkeypatch):
    started = threading.Event()
    finish = threading.Event()

    def backfill():
        started.set()
        if not finish.wait(timeout=2):
            raise TimeoutError("Test did not release the backfill.")
        return 1

    monkeypatch.setattr(
        main,
        "backfill_website_analytics_indexes",
        backfill,
    )

    async def exercise_backfill():
        task = asyncio.create_task(
            main._backfill_website_analytics_indexes_in_background()
        )
        try:
            assert await asyncio.wait_for(
                asyncio.to_thread(started.wait),
                timeout=1,
            )
            assert not task.done()
        finally:
            finish.set()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(exercise_backfill())
