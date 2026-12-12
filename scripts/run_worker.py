"""Background worker: runs durable jobs from platform.jobs, relays the outbox, reports backlog.

    python scripts/run_worker.py            # runs until SIGINT/SIGTERM

Start as many copies as you need; workers claim jobs with FOR UPDATE SKIP LOCKED so they never
double-run a job, and outbox relays claim rows the same way. Queues served: embedding, etl,
ingestion.
"""

from __future__ import annotations

import asyncio
import signal

from auditmind_api.etl.interface.dependencies import ETL_QUEUE, handle_etl_queue_job
from auditmind_api.ingestion.interface.dependencies import (
    INGESTION_QUEUE,
    handle_ingestion_queue_job,
)
from auditmind_api.retrieval.interface.dependencies import (
    EMBEDDING_QUEUE,
    handle_embedding_queue_job,
)
from auditmind_api.shared.backlog import run_backlog_reporter
from auditmind_api.shared.database import get_session_factory
from auditmind_api.shared.jobs import get_job_queue, run_worker
from auditmind_api.shared.logging import configure_logging
from auditmind_api.shared.outbox import PgNotifyPublisher, run_relay
from auditmind_api.shared.settings import get_settings
from auditmind_api.shared.telemetry import configure_providers, shutdown_telemetry


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    tracer_provider, meter_provider = configure_providers(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    queue = get_job_queue()
    factory = get_session_factory()
    try:
        await asyncio.gather(
            run_worker(queue, EMBEDDING_QUEUE, handle_embedding_queue_job, stop=stop),
            run_worker(queue, ETL_QUEUE, handle_etl_queue_job, stop=stop),
            run_worker(queue, INGESTION_QUEUE, handle_ingestion_queue_job, stop=stop),
            run_relay(factory, PgNotifyPublisher(), stop=stop),
            run_backlog_reporter(factory, stop=stop),
        )
    finally:
        shutdown_telemetry(tracer_provider, meter_provider)


if __name__ == "__main__":
    asyncio.run(main())
