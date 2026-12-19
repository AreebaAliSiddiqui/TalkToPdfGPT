import argparse
import logging
import os
import sys
import time

from cloud_sync.sync_engine import run_due_syncs
from db.database import is_db_configured


def run_once(force=False, interval_seconds=None, limit=100):
    return run_due_syncs(force=force, interval_seconds=interval_seconds, limit=limit)


def worker_main(argv=None):
    parser = argparse.ArgumentParser(description="Run scheduled cloud folder syncs.")
    parser.add_argument("--once", action="store_true", help="Run one pass over due sources and exit.")
    parser.add_argument("--force", action="store_true", help="Ignore SYNC_INTERVAL_SECONDS for this pass.")
    parser.add_argument("--interval", type=int, default=None, help="Override sync interval in seconds.")
    parser.add_argument("--limit", type=int, default=100, help="Maximum sources to process per pass.")
    parser.add_argument("--poll", type=float, default=None, help="Seconds between worker passes in loop mode.")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    logger = logging.getLogger("cloud_sync.worker")
    if not is_db_configured():
        logger.warning(
            "DATABASE_URL is not configured; cloud sync worker is using process-local memory storage."
        )

    if args.once:
        results = run_once(force=args.force, interval_seconds=args.interval, limit=args.limit)
        logger.info("Cloud sync pass complete: %s source(s) processed", len(results))
        return 0

    try:
        poll_seconds = args.poll if args.poll is not None else float(os.getenv("SYNC_WORKER_POLL_SECONDS", "60"))
    except ValueError:
        poll_seconds = 60.0
    poll_seconds = max(1.0, poll_seconds)
    logger.info("Cloud sync worker started; polling every %.0fs", poll_seconds)
    while True:
        try:
            results = run_once(force=args.force, interval_seconds=args.interval, limit=args.limit)
            if results:
                logger.info("Cloud sync pass processed %s source(s)", len(results))
        except Exception:
            logger.exception("Cloud sync worker pass failed")
        try:
            time.sleep(poll_seconds)
        except KeyboardInterrupt:
            break
    return 0


if __name__ == "__main__":
    sys.exit(worker_main())
