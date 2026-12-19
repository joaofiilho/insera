"""Ponto de entrada: ``uv run insera-worker``."""

from __future__ import annotations

import asyncio
import logging
import signal

from insera_db import PostgresJobQueue, create_engine, verify_app_role
from insera_ingestion import PlumberPdfParser, TesseractOcr
from insera_storage import S3ObjectStore, S3Settings

from insera_worker.pipeline import IngestionPipeline
from insera_worker.runner import Worker
from insera_worker.settings import WorkerSettings

log = logging.getLogger("insera_worker")


async def _main() -> None:
    settings = WorkerSettings()  # type: ignore[call-arg]
    engine = create_engine(settings.database_url)
    await verify_app_role(engine)

    ocr = TesseractOcr(settings.ocr_lang) if settings.ocr_enabled else None
    if ocr is not None and not ocr.available():
        log.warning("Tesseract (%s) indisponível: PDFs escaneados vão falhar", settings.ocr_lang)
    store = S3ObjectStore(
        S3Settings(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key,
        )
    )
    worker = Worker(
        engine,
        PostgresJobQueue(engine),
        IngestionPipeline(engine, store, PlumberPdfParser(ocr)),
        max_attempts=settings.max_attempts,
        backoff_base_seconds=settings.backoff_base_seconds,
        lease=settings.lease,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    log.info("worker iniciado")
    try:
        await worker.run_forever(
            stop,
            poll_interval=settings.poll_interval_seconds,
            max_idle_interval=settings.max_idle_interval_seconds,
        )
    finally:
        await engine.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(_main())


if __name__ == "__main__":
    main()
