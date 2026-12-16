"""Independent download and publishing loops over one durable SQLite queue."""
import asyncio
import logging
from .database import claim_next_job, claim_next_publish_job, get_job
from .downloader import process_job, publish_job
from .config import WORKER_POLL_SECONDS, YOUTUBE_PUBLISH_INTERVAL_SECONDS

logger = logging.getLogger("clipvault.worker")

async def _loop_wait(stop_event):
    try: await asyncio.wait_for(stop_event.wait(), timeout=WORKER_POLL_SECONDS)
    except asyncio.TimeoutError: pass

async def _download_loop(stop_event):
    while not stop_event.is_set():
        try:
            job = await asyncio.to_thread(claim_next_job)
            if job:
                logger.info("Claimed download job %s (attempt %s/%s)", job["id"], job["attempt"], job["max_attempts"])
                await asyncio.to_thread(process_job, job)
                continue
        except asyncio.CancelledError: raise
        except Exception: logger.exception("Download worker loop error")
        await _loop_wait(stop_event)

async def _publish_loop(stop_event):
    while not stop_event.is_set():
        try:
            job = await asyncio.to_thread(claim_next_publish_job, YOUTUBE_PUBLISH_INTERVAL_SECONDS)
            if job:
                job = await asyncio.to_thread(get_job, job["id"]) or job
                logger.info("Publishing scheduled video %s", job["id"])
                await asyncio.to_thread(publish_job, job)
                continue
        except asyncio.CancelledError: raise
        except Exception: logger.exception("Publishing worker loop error")
        await _loop_wait(stop_event)

async def run_worker(stop_event):
    logger.info("ClipVault download and publishing workers online")
    tasks = [asyncio.create_task(_download_loop(stop_event)), asyncio.create_task(_publish_loop(stop_event))]
    try: await asyncio.gather(*tasks)
    finally:
        for task in tasks: task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    logger.info("ClipVault workers stopped")
