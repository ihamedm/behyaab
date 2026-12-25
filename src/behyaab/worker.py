"""Background worker entry point (placeholder until the queue ADR).

Sleeps and logs a heartbeat so the compose stack runs from a clean clone.
The real pipeline (hash, chunk, embed) lands in Phase 1 (P1.5).
"""

import logging
import time

from behyaab.logging_config import setup_logging

logger = logging.getLogger("behyaab.worker")


def main() -> None:
    setup_logging()
    logger.info("worker started (placeholder; real pipeline in P1.5)")
    while True:
        time.sleep(60)
        logger.info("worker heartbeat")


if __name__ == "__main__":
    main()
