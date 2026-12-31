"""RabbitMQ report + host backup consumer (run.py --worker and scripts/rabbit_worker.py)."""

from __future__ import annotations

import logging
import os
import threading

from app.config import get_settings
from app.logging_config import setup_logging
from app.rabbitmq import get_rabbitmq_client

logger = logging.getLogger("exfin.rabbit_worker")


def handle_job(payload: dict) -> None:
    """Stub handler — ileride query_id + MSSQL run bağlanacak."""
    job_id = payload.get("job_id")
    qid = payload.get("query_id")
    tenant = payload.get("tenant_code") or "-"
    logger.info(
        "report job received job_id=%s query_id=%s tenant=%s firm=%s period=%s",
        job_id,
        qid,
        tenant,
        payload.get("firm_no") or "-",
        payload.get("period") or "-",
    )
    logger.info("report job stub done job_id=%s (no-op)", job_id)


def handle_host_job(payload: dict) -> None:
    """SQL/masaüstü yedek işi. Uzun sürer; API sürecini bloklamaz."""
    os.environ["EXFIN_HOST_JOB"] = "1"
    kind = str(payload.get("type") or "")
    job_id = payload.get("job_id")
    if kind == "gofile_link":
        from app.clients.host_backup import run_gofile_link

        file_id = str(payload.get("file_id") or "")
        logger.info("gofile link job start job_id=%s", job_id)
        try:
            result = run_gofile_link(file_id)
            logger.info("gofile link job done job_id=%s ok=%s", job_id, result.get("ok"))
        except Exception as exc:
            logger.warning("gofile link job failed job_id=%s error=%s", job_id, str(exc)[:240])
        return
    if kind != "host_backup":
        logger.info("host job ignored type=%s job_id=%s", kind or "-", job_id)
        return
    from app.clients.host_backup import run_backup

    logger.info("host backup job start job_id=%s manual=%s", job_id, payload.get("manual"))
    try:
        raw_databases = payload.get("databases")
        databases = [str(item) for item in raw_databases] if isinstance(raw_databases, list) else None
        result = run_backup(
            manual=bool(payload.get("manual")),
            keep_local=bool(payload.get("keep_local")),
            sql_only=bool(payload.get("sql_only")),
            databases=databases,
        )
        logger.info(
            "host backup job done job_id=%s ok=%s files=%s",
            job_id,
            result.get("ok"),
            len(result.get("files") or []),
        )
    except Exception as exc:
        logger.warning("host backup job failed job_id=%s error=%s", job_id, str(exc)[:240])


def main() -> int:
    settings = get_settings()
    setup_logging(settings.log_level)
    client = get_rabbitmq_client()
    if not client.configured:
        logger.error("RABBITMQ_URL boş — worker çıkıyor (graceful; API çalışmaya devam eder)")
        return 1
    st = client.status(live_check=True)
    if not st.get("reachable"):
        logger.error("RabbitMQ erişilemiyor: %s", st.get("last_error"))
        return 2
    backup_queue = (getattr(settings, "rabbitmq_backup_queue", "") or "").strip() or "exfin.host.backup"
    logger.info(
        "worker start report_queue=%s backup_queue=%s host=%s",
        st.get("report_queue"),
        backup_queue,
        st.get("url_host"),
    )
    backup_thread = threading.Thread(
        target=lambda: client.consume_forever(handle_host_job, queue=backup_queue),
        name="exfin-backup-consumer",
        daemon=True,
    )
    backup_thread.start()
    try:
        client.consume_forever(handle_job)
    except KeyboardInterrupt:
        logger.info("worker stopped (KeyboardInterrupt)")
    return 0
